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
               ('env1', 'SwitchBot', 'CC:DD', 60, 'connected', 'switchbot_meter', '2026-12-10 12:00:00')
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
