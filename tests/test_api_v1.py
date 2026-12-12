"""API v1 (/api/v1) のテスト。実行: python -m pytest tests/test_api_v1.py"""
import io
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import database  # noqa: E402

TOKEN = 'test-token'
AUTH = {'Authorization': f'Bearer {TOKEN}'}
DAY = '2026-12-10'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DATABASE_PATH', str(tmp_path / 'test.db'))
    from app import create_app
    app = create_app()
    app.config.update(
        TESTING=True,
        API_TOKEN=TOKEN,
        ANTHROPIC_API_KEY='dummy',
        OBSERVATION_IMAGE_FOLDER=str(tmp_path / 'obs_images'),
        UPLOAD_FOLDER=str(tmp_path / 'plant_images'),
    )
    _seed()
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def _seed():
    conn = database.get_db_connection()
    conn.execute("""
        INSERT INTO plants (plant_id, genus, species, variety, image_url,
            growing_fast_temp_high, growing_fast_temp_low, cold_dormancy_temp_high,
            lethal_temp_high, lethal_temp_low, watering_growing, monthly_temps_json)
        VALUES ('lib1', 'Agave', 'titanota', NULL, '/static/lib.jpg',
            35, 20, 5, 45, -2, 'Water when dry', '{"1": 10}')
    """)
    conn.execute("""
        INSERT INTO devices (device_id, device_name, mac_address, battery_level, connection_status, device_type, last_seen)
        VALUES ('soil1', 'Soil Sensor', 'AA:BB', 80, 'connected', 'plant_sensor', '2026-12-10 12:00:00'),
               ('env1', 'SwitchBot', 'CC:DD', 60, 'connected', 'switchbot_meter', '2026-12-10 12:00:00'),
               ('other1', 'Hub', 'EE:FF', NULL, 'disconnected', 'unknown_type', NULL)
    """)
    conn.execute("""
        INSERT INTO managed_plants (managed_plant_id, plant_name, library_plant_id,
            assigned_plant_sensor_id, assigned_switchbot_id, watering_days_fast_growth)
        VALUES ('p1', 'アガベ', 'lib1', 'soil1', 'env1', 3),
               ('p2', 'ベンケイソウ', NULL, NULL, 'env1', NULL)
    """)
    conn.executemany("""
        INSERT INTO sensor_data (device_id, timestamp, temperature, humidity, light_lux, soil_moisture)
        VALUES (?, ?, ?, ?, ?, ?)
    """, [
        ('soil1', '2026-12-10 08:00:00', 18.0, 50.0, 1000.0, 1.2),
        ('soil1', '2026-12-10 08:30:00', 20.0, 48.0, 3000.0, 1.3),
        ('soil1', '2026-12-10 20:00:00', 16.0, 55.0, 0.0, 1.4),
        ('env1', '2026-12-10 21:00:00', 15.0, 60.0, None, None),
    ])
    conn.execute("""
        INSERT INTO daily_plant_analysis (managed_plant_id, analysis_date, daily_temp_max, daily_temp_min,
            daily_temp_ave, daily_humidity_ave, daily_light_max, daily_soil_moisture_ave,
            growth_period, survival_limit_status, watering_status, watering_advice)
        VALUES ('p1', '2026-12-10', 20, 16, 18, 51, 3000, 1.3,
            'fast_growth', 'safe', 'dry', 'Watering needed (Dry for 3 days)')
    """)
    conn.execute("""
        INSERT INTO plant_observations (managed_plant_id, observed_at, watered, notes, observation_images)
        VALUES ('p1', '2026-12-05', 1, '水やり', '[]'),
               ('p1', '2026-12-08', 0, '新芽', '["/static/uploads/observation_images/a.jpg"]')
    """)
    conn.commit()
    conn.close()


# --- 認証 ---

def test_requires_bearer_token(client):
    assert client.get('/api/v1/meta').status_code == 401
    res = client.get('/api/v1/meta', headers={'Authorization': 'Bearer wrong'})
    assert res.status_code == 401
    assert res.get_json()['error']['code'] == 'unauthorized'


def test_rejects_everything_when_token_not_configured(app, client):
    app.config['API_TOKEN'] = None
    assert client.get('/api/v1/meta', headers=AUTH).status_code == 401


# --- meta / plants ---

def test_meta(client):
    body = client.get('/api/v1/meta', headers=AUTH).get_json()
    assert body['api_version'].startswith('1.')
    assert body['server_time'].endswith('+09:00')
    assert 'observations' in body['features']


def test_list_plants(client):
    body = client.get(f'/api/v1/plants?date={DAY}', headers=AUTH).get_json()
    plants = {p['plant_id']: p for p in body['plants']}
    p1 = plants['p1']
    assert p1['name'] == 'アガベ'
    assert p1['image_url'] == '/static/lib.jpg'
    assert p1['library']['genus'] == 'Agave'
    assert p1['latest_reading']['source'] == 'soil_sensor'
    assert p1['latest_reading']['timestamp'] == '2026-12-10T20:00:00+09:00'
    assert p1['latest_reading']['battery_level'] == 80
    assert p1['latest_reading']['soil_temperature3'] is None
    assert p1['analysis'] == {
        'analysis_date': '2026-12-10', 'growth_period': 'fast_growth',
        'survival_limit_status': 'safe', 'soil_state': 'dry',
        'watering_advice': 'Watering needed (Dry for 3 days)',
    }
    p2 = plants['p2']
    assert p2['library'] is None
    assert p2['latest_reading']['source'] == 'environment_sensor'
    assert p2['analysis'] is None


def test_get_plant_detail_and_404(client):
    body = client.get('/api/v1/plants/p1', headers=AUTH).get_json()
    assert [d['role'] for d in body['devices']] == ['soil_sensor', 'environment_sensor']
    assert body['devices'][0]['last_seen'] == '2026-12-10T12:00:00+09:00'
    assert body['thresholds']['lethal_temp_low'] == -2
    assert body['watering']['guidance_growing'] == 'Water when dry'
    assert body['watering']['dry_days_fast_growth'] == 3
    assert body['monthly_temps'] == {'1': 10}

    res = client.get('/api/v1/plants/nope', headers=AUTH)
    assert res.status_code == 404
    assert res.get_json()['error']['code'] == 'not_found'


def test_summary(client):
    body = client.get(f'/api/v1/plants/p1/summary?date={DAY}', headers=AUTH).get_json()
    assert body['date'] == DAY
    assert body['analysis']['growth_period'] == 'fast_growth'
    assert body['today']['temp_max'] == 20
    assert body['data_age_minutes'] == 239  # 20:00 から 23:59:59 まで
    assert body['last_watered_on'] == '2026-12-05'
    assert body['days_since_watered'] == 5
    assert [e['observed_on'] for e in body['recent_events']] == ['2026-12-08', '2026-12-05']


# --- sensors ---

def test_sensor_history_raw_and_aggregated(client):
    raw = client.get(f'/api/v1/plants/p1/sensor-history?period=24h&date={DAY}', headers=AUTH).get_json()
    assert raw['source'] == 'soil_sensor' and raw['device_id'] == 'soil1'
    assert len(raw['points']) == 3
    assert raw['points'][0]['timestamp'] == '2026-12-10T08:00:00+09:00'

    agg = client.get(f'/api/v1/plants/p1/sensor-history?period=7d&date={DAY}', headers=AUTH).get_json()
    assert len(agg['points']) == 2  # 8時台と20時台
    first = agg['points'][0]
    assert first['timestamp'] == '2026-12-10T08:00:00+09:00'
    assert first['temperature'] == 19.0
    assert first['temperature_max'] == 20.0 and first['temperature_min'] == 18.0

    env = client.get(f'/api/v1/plants/p1/sensor-history?source=environment_sensor&date={DAY}',
                     headers=AUTH).get_json()
    assert env['source'] == 'environment_sensor' and len(env['points']) == 1

    none = client.get(f'/api/v1/plants/p2/sensor-history?source=soil_sensor&date={DAY}', headers=AUTH).get_json()
    assert none['source'] is None and none['points'] == []


def test_sensor_history_rejects_bad_period(client):
    res = client.get('/api/v1/plants/p1/sensor-history?period=2d', headers=AUTH)
    assert res.status_code == 400
    assert res.get_json()['error']['code'] == 'bad_request'


def test_daily_analysis(client):
    body = client.get(f'/api/v1/plants/p1/daily-analysis?from=2026-12-01&to={DAY}', headers=AUTH).get_json()
    assert len(body['days']) == 1
    day = body['days'][0]
    assert day['temperature'] == {'max': 20, 'min': 16, 'ave': 18}
    assert day['soil_state'] == 'dry'
    res = client.get('/api/v1/plants/p1/daily-analysis?from=2026-12-11&to=2026-12-10', headers=AUTH)
    assert res.status_code == 400


# --- observations ---

def test_list_observations_with_paging(client):
    body = client.get(f'/api/v1/plants/p1/observations?from=2026-12-01&to={DAY}&limit=1',
                      headers=AUTH).get_json()
    assert body['total'] == 2
    obs = body['observations'][0]
    assert obs['observed_on'] == '2026-12-08'
    assert obs['images'] == ['/static/uploads/observation_images/a.jpg']
    assert obs['watered'] is False and obs['event_new_bud'] is False
    page2 = client.get(f'/api/v1/plants/p1/observations?from=2026-12-01&to={DAY}&limit=1&offset=1',
                       headers=AUTH).get_json()
    assert page2['observations'][0]['observed_on'] == '2026-12-05'


def _post_observation(client, request_id, **extra):
    data = {'client_request_id': request_id, 'observed_on': '2026-12-11',
            'watered': 'true', 'event_new_bud': 'false', 'notes': ' 新芽が出た ', **extra}
    return client.post('/api/v1/plants/p1/observations', data=data, headers=AUTH,
                       content_type='multipart/form-data')


def test_create_observation_with_image_is_idempotent(app, client):
    request_id = str(uuid.uuid4())
    res = _post_observation(client, request_id, images=[(io.BytesIO(b'fake-jpeg'), 'leaf.jpg')])
    assert res.status_code == 201
    created = res.get_json()
    assert created['plant_id'] == 'p1'
    assert created['observed_on'] == '2026-12-11'
    assert created['watered'] is True and created['event_new_bud'] is False
    assert created['notes'] == '新芽が出た'
    assert created['client_request_id'] == request_id
    assert len(created['images']) == 1
    saved_name = created['images'][0].rsplit('/', 1)[-1]
    assert os.path.exists(os.path.join(app.config['OBSERVATION_IMAGE_FOLDER'], saved_name))

    again = _post_observation(client, request_id, images=[(io.BytesIO(b'fake-jpeg'), 'leaf.jpg')])
    assert again.status_code == 200
    assert again.get_json()['id'] == created['id']
    assert len(os.listdir(app.config['OBSERVATION_IMAGE_FOLDER'])) == 1

    months = client.get('/api/v1/plants/p1/observation-months', headers=AUTH).get_json()
    assert months['months'] == ['2026-12']


@pytest.mark.parametrize('extra, message_part', [
    ({'client_request_id': 'not-a-uuid'}, 'client_request_id'),
    ({'watered': 'maybe'}, 'watered'),
    ({'observed_on': '12/11'}, 'observed_on'),
    ({'images': [(io.BytesIO(b'x'), 'a.exe')]}, '画像形式'),
    ({'images': [(io.BytesIO(b'x'), f'{i}.jpg') for i in range(4)]}, '3 枚'),
])
def test_create_observation_validation(client, extra, message_part):
    request_id = extra.pop('client_request_id', str(uuid.uuid4()))
    res = _post_observation(client, request_id, **extra)
    assert res.status_code == 400
    assert message_part in res.get_json()['error']['message']


def test_create_observation_unknown_plant(client):
    res = client.post('/api/v1/plants/nope/observations', headers=AUTH,
                      data={'client_request_id': str(uuid.uuid4())}, content_type='multipart/form-data')
    assert res.status_code == 404


# --- ai ---

def test_parse_observation(client, monkeypatch):
    calls = {}

    def fake_parse(text, *, api_key, model, today, plant_label=None):
        calls.update(text=text, model=model, plant_label=plant_label)
        from blueprints.api_v1.ai import normalize_draft
        return normalize_draft({'watered': True, 'event_new_bud': 'yes', 'pest_detected': ' ',
                                'notes': '新芽', 'observed_on': '2026-12-09'})

    monkeypatch.setattr('blueprints.api_v1.ai.parse_observation_text', fake_parse)
    res = client.post('/api/v1/observations/parse', headers=AUTH,
                      json={'text': ' 昨日水やりした ', 'plant_id': 'p1'})
    assert res.status_code == 200
    body = res.get_json()
    assert body['watered'] is True
    assert body['event_new_bud'] is False  # 真偽値でない値は false にする
    assert body['pest_detected'] is None
    assert body['observed_on'] == '2026-12-09'
    assert body['source_text'] == '昨日水やりした'
    assert calls['plant_label'] == 'アガベ（Agave titanota）'
    assert calls['model'] == 'claude-opus-5-5'


def test_parse_observation_validation(client):
    assert client.post('/api/v1/observations/parse', headers=AUTH, json={'text': ''}).status_code == 400
    assert client.post('/api/v1/observations/parse', headers=AUTH,
                       json={'text': 'a', 'plant_id': 'nope'}).status_code == 404


def test_parse_observation_without_api_key(app, client):
    app.config['ANTHROPIC_API_KEY'] = None
    res = client.post('/api/v1/observations/parse', headers=AUTH, json={'text': '水やり'})
    assert res.status_code == 503
    assert res.get_json()['error']['code'] == 'ai_not_configured'


def test_existing_web_observation_api_still_works(client):
    """既存の Web 画面用 API が、列の追加後も動くこと。"""
    res = client.get('/api/plants/p1/observations?year=2026&month=12', auth=('admin', 'plant'))
    assert res.status_code == 200
    assert len(res.get_json()['observations']) == 2


# --- 性能（インデックス） ---

def test_sensor_data_queries_use_index(app):
    """最新値と期間の取得が sensor_data 全体を読まず、インデックスを使うこと。"""
    conn = database.get_db_connection()
    try:
        names = [r['name'] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'sensor_data'")]
        assert 'idx_sensor_data_device_timestamp' in names

        queries = [
            ("SELECT * FROM sensor_data WHERE device_id = ? AND timestamp <= ? ORDER BY timestamp DESC LIMIT 1",
             ('soil1', '2026-12-10 23:59:59')),
            ("SELECT * FROM sensor_data WHERE device_id = ? AND timestamp BETWEEN ? AND ? ORDER BY timestamp ASC",
             ('soil1', '2026-12-10 00:00:00', '2026-12-10 23:59:59')),
        ]
        for sql, params in queries:
            plan = ' '.join(row['detail'] for row in conn.execute('EXPLAIN QUERY PLAN ' + sql, params))
            assert 'USING INDEX idx_sensor_data_device_timestamp' in plan, plan
    finally:
        conn.close()


# --- alerts ---

def _set_now(monkeypatch, text):
    """API の「今」を固定する（DB の時刻と同じく、+09:00 の現地時刻）。"""
    from datetime import datetime, timedelta, timezone
    from blueprints.api_v1 import serializers
    fixed = datetime.fromisoformat(text).replace(tzinfo=timezone(timedelta(hours=9)))
    monkeypatch.setattr(serializers, 'now_local', lambda: fixed)


def _alerts(client):
    res = client.get('/api/v1/alerts', headers=AUTH)
    assert res.status_code == 200
    return res.get_json()


def _execute(sql, params=()):
    conn = database.get_db_connection()
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def test_meta_lists_alerts_feature(client):
    assert 'alerts' in client.get('/api/v1/meta', headers=AUTH).get_json()['features']


def test_alerts_soil_dry_only_when_sensors_are_fresh(client, monkeypatch):
    _set_now(monkeypatch, '2026-12-10 21:30:00')
    body = _alerts(client)
    assert body['generated_at'] == '2026-12-10T21:30:00+09:00'
    assert [a['alert_id'] for a in body['alerts']] == ['p1:soil_dry']
    alert = body['alerts'][0]
    assert alert['severity'] == 'warning'
    assert alert['plant_name'] == 'アガベ'
    assert '土が乾いて' in alert['message']
    # 項目は値が無くても省略しない
    assert alert['value'] is None and alert['device_id'] is None


def test_alerts_sensor_stale(client, monkeypatch):
    _set_now(monkeypatch, '2026-12-11 02:00:00')
    ids = {a['alert_id']: a for a in _alerts(client)['alerts']}
    assert 'p1:sensor_stale:soil1' in ids  # 20:00 から 6 時間
    assert 'p1:sensor_stale:env1' in ids
    assert 'p2:sensor_stale:env1' in ids
    stale = ids['p1:sensor_stale:soil1']
    assert '6 時間' in stale['message']
    assert stale['measured_at'] == '2026-12-10T20:00:00+09:00'
    # 昨日の分析の水切れは、まだ出す
    assert 'p1:soil_dry' in ids


def test_alerts_lethal_high_from_current_temperature(client, monkeypatch):
    _execute("INSERT INTO sensor_data (device_id, timestamp, temperature) VALUES ('env1', '2026-12-10 21:20:00', 46.5)")
    _set_now(monkeypatch, '2026-12-10 21:30:00')
    alerts = _alerts(client)['alerts']
    first = alerts[0]  # critical が先頭
    assert first['alert_id'] == 'p1:lethal_high'
    assert first['severity'] == 'critical'
    assert first['value'] == 46.5 and first['threshold'] == 45
    assert '46.5℃' in first['message'] and '45℃' in first['message']
    # ライブラリが無い植物（p2）には致死温度の判定をしない
    assert not any(a['plant_id'] == 'p2' for a in alerts)


def test_alerts_lethal_from_todays_analysis(client, monkeypatch):
    _execute("UPDATE daily_plant_analysis SET survival_limit_status = 'lethal_low' WHERE managed_plant_id = 'p1'")
    _set_now(monkeypatch, '2026-12-10 21:30:00')
    ids = {a['alert_id']: a for a in _alerts(client)['alerts']}
    lethal = ids['p1:lethal_low']
    assert lethal['severity'] == 'critical'
    assert lethal['threshold'] == -2 and lethal['value'] is None
    assert '今日' in lethal['message']
    # 次の日になったら、前の日の分析の致死温度は出さない
    _set_now(monkeypatch, '2026-12-11 00:10:00')
    assert 'p1:lethal_low' not in {a['alert_id'] for a in _alerts(client)['alerts']}


def test_alerts_battery_low(client, monkeypatch):
    _execute("UPDATE devices SET battery_level = 12 WHERE device_id = 'soil1'")
    _set_now(monkeypatch, '2026-12-10 21:30:00')
    ids = {a['alert_id']: a for a in _alerts(client)['alerts']}
    battery = ids['p1:battery_low:soil1']
    assert battery['value'] == 12 and battery['threshold'] == 20
    assert '12%' in battery['message']


def test_alerts_requires_token(client):
    assert client.get('/api/v1/alerts').status_code == 401


# --- 植物の追加（v1.2.0） ---

def _post_plant(client, request_id, **fields):
    data = {'client_request_id': request_id, 'name': '新しいアガベ', **fields}
    return client.post('/api/v1/plants', headers=AUTH, data=data, content_type='multipart/form-data')


def test_meta_lists_plant_create_feature(client):
    body = client.get('/api/v1/meta', headers=AUTH).get_json()
    assert body['api_version'] == '1.2.0'
    assert 'plant_create' in body['features']


def test_list_library_plants(client):
    body = client.get('/api/v1/library-plants', headers=AUTH).get_json()
    assert body['library_plants'] == [{
        'library_plant_id': 'lib1', 'genus': 'Agave', 'species': 'titanota', 'variety': None,
        'origin_country': None, 'origin_region': None, 'image_url': '/static/lib.jpg',
    }]


def test_list_devices_with_roles_and_assignments(client):
    devices = client.get('/api/v1/devices', headers=AUTH).get_json()['devices']
    by_id = {d['device_id']: d for d in devices}
    assert set(by_id) == {'soil1', 'env1'}  # 割り当てられない種類は返さない
    assert by_id['soil1']['role'] == 'soil_sensor'
    assert by_id['soil1']['assigned_plant_ids'] == ['p1']
    assert by_id['soil1']['last_seen'] == '2026-12-10T12:00:00+09:00'
    assert by_id['env1']['role'] == 'environment_sensor'
    assert sorted(by_id['env1']['assigned_plant_ids']) == ['p1', 'p2']


def test_create_plant_with_image_is_idempotent(app, client):
    request_id = str(uuid.uuid4())
    res = _post_plant(client, request_id, library_plant_id='lib1', soil_sensor_id='soil1',
                      environment_sensor_id='env1', image=(io.BytesIO(b'fake-jpeg'), 'pot.jpg'))
    assert res.status_code == 201
    created = res.get_json()
    assert created['name'] == '新しいアガベ'
    assert created['library']['genus'] == 'Agave'
    assert created['image_url'].startswith('/static/uploads/plant_images/plant_')
    assert [d['role'] for d in created['devices']] == ['soil_sensor', 'environment_sensor']
    assert created['thresholds']['lethal_temp_high'] == 45
    saved_name = created['image_url'].rsplit('/', 1)[-1]
    assert os.path.exists(os.path.join(app.config['UPLOAD_FOLDER'], saved_name))

    again = _post_plant(client, request_id, name='別の名前', image=(io.BytesIO(b'fake-jpeg'), 'pot.jpg'))
    assert again.status_code == 200
    assert again.get_json()['plant_id'] == created['plant_id']
    assert again.get_json()['name'] == '新しいアガベ'
    assert len(os.listdir(app.config['UPLOAD_FOLDER'])) == 1

    plants = client.get('/api/v1/plants', headers=AUTH).get_json()['plants']
    assert created['plant_id'] in [p['plant_id'] for p in plants]
    assert client.get(f"/api/v1/plants/{created['plant_id']}", headers=AUTH).status_code == 200


def test_create_plant_minimal(client):
    res = _post_plant(client, str(uuid.uuid4()), name='  名前だけ  ')
    assert res.status_code == 201
    body = res.get_json()
    assert body['name'] == '名前だけ'
    assert body['library'] is None and body['image_url'] is None
    assert body['devices'] == [] and body['latest_reading'] is None


@pytest.mark.parametrize('extra, message_part', [
    ({'client_request_id': 'not-a-uuid'}, 'client_request_id'),
    ({'name': '   '}, 'name'),
    ({'name': 'x' * 101}, '100 文字'),
    ({'library_plant_id': 'nope'}, 'nope'),
    ({'soil_sensor_id': 'nope'}, 'nope'),
    ({'soil_sensor_id': 'env1'}, 'soil_sensor'),
    ({'environment_sensor_id': 'soil1'}, 'environment_sensor'),
    ({'image': (io.BytesIO(b'x'), 'a.exe')}, '画像形式'),
    ({'image': [(io.BytesIO(b'x'), '1.jpg'), (io.BytesIO(b'x'), '2.jpg')]}, '1 枚'),
])
def test_create_plant_validation(app, client, extra, message_part):
    fields = {'client_request_id': str(uuid.uuid4()), 'name': 'テスト', **extra}
    res = client.post('/api/v1/plants', headers=AUTH, data=fields, content_type='multipart/form-data')
    assert res.status_code == 400
    assert message_part in res.get_json()['error']['message']
    assert not os.path.exists(app.config['UPLOAD_FOLDER']) or not os.listdir(app.config['UPLOAD_FOLDER'])


def test_create_plant_requires_token(client):
    res = client.post('/api/v1/plants', data={'client_request_id': str(uuid.uuid4()), 'name': 'x'},
                      content_type='multipart/form-data')
    assert res.status_code == 401
