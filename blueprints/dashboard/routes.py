from flask import Blueprint, render_template, request, jsonify, Response, abort, current_app, url_for
from datetime import date, timedelta
import json
import os
import time
import uuid
import httpx
import logging
import device_manager as dm
from functools import wraps

logger = logging.getLogger(__name__)

# Blueprintオブジェクトを作成
dashboard_bp = Blueprint('dashboard', __name__, template_folder='../../templates', static_folder='../../static')

# --- 認証デコレーター ---
from config import BASIC_AUTH_USERNAME, BASIC_AUTH_PASSWORD

def check_auth(username, password):
    return username == BASIC_AUTH_USERNAME and password == BASIC_AUTH_PASSWORD

def authenticate():
    return Response('Could not verify your access level for that URL.\nYou have to login with proper credentials', 401, {'WWW-Authenticate': 'Basic realm="Login Required"'})

def requires_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.authorization
        if not auth or not check_auth(auth.username, auth.password):
            return authenticate()
        return f(*args, **kwargs)
    return decorated

# --- データ取得関数 ---
def get_plant_centric_data(selected_date_str):
    """
    管理されている植物を中心としたダッシュボード用のデータを集約して取得する。
    Soil Sensorが割り当てられている場合は、そのデータを優先的に使用する。
    """
    conn = dm.get_db_connection()
    
    managed_plants_rows = conn.execute("""
        SELECT
            mp.managed_plant_id, mp.plant_name, mp.library_plant_id,
            mp.assigned_plant_sensor_id, mp.assigned_switchbot_id,
            p.genus, p.species, p.variety, p.image_url
        FROM managed_plants mp
        LEFT JOIN plants p ON mp.library_plant_id = p.plant_id
        ORDER BY mp.plant_name
    """).fetchall()

    dashboard_data = []
    for row in managed_plants_rows:
        plant_data = dict(row)
        end_of_day_str = f"{selected_date_str} 23:59:59"

        # 分析結果を取得
        analysis = conn.execute("""
            SELECT growth_period, watering_advice, watering_status, survival_limit_status
            FROM daily_plant_analysis
            WHERE managed_plant_id = ? AND analysis_date <= ?
            ORDER BY analysis_date DESC LIMIT 1
        """, (plant_data['managed_plant_id'], selected_date_str)).fetchone()
        plant_data['analysis'] = dict(analysis) if analysis else {}

        # センサーデータを取得
        plant_data['sensors'] = {}
        sensor_data = None

        # 土壌センサーが割り当てられている場合、それを最優先
        if plant_data['assigned_plant_sensor_id']:
            sensor_data = conn.execute("""
                SELECT s.temperature, s.humidity, s.light_lux, s.soil_moisture,
                       s.soil_temperature1, s.soil_temperature2,
                       s.soil_temperature3, s.soil_temperature4,
                       s.capacitance_ch1, s.capacitance_ch2,
                       s.capacitance_ch3, s.capacitance_ch4,
                       d.battery_level, s.timestamp
                FROM sensor_data s JOIN devices d ON s.device_id = d.device_id
                WHERE s.device_id = ? AND s.timestamp <= ?
                ORDER BY s.timestamp DESC LIMIT 1
            """, (plant_data['assigned_plant_sensor_id'], end_of_day_str)).fetchone()
            plant_data['sensors']['source'] = 'soil_sensor'

        # 土壌センサーのデータがない、または割り当てられていない場合、環境センサーをフォールバックとして使用
        if not sensor_data and plant_data['assigned_switchbot_id']:
            sensor_data = conn.execute("""
                SELECT s.temperature, s.humidity, d.battery_level, s.timestamp
                FROM sensor_data s JOIN devices d ON s.device_id = d.device_id
                WHERE s.device_id = ? AND s.timestamp <= ?
                ORDER BY s.timestamp DESC LIMIT 1
            """, (plant_data['assigned_switchbot_id'], end_of_day_str)).fetchone()
            plant_data['sensors']['source'] = 'environment_sensor'
        
        plant_data['sensors']['primary'] = dict(sensor_data) if sensor_data else {}
        
        dashboard_data.append(plant_data)
        
    conn.close()
    return dashboard_data

# --- ルート定義 ---

@dashboard_bp.route('/')
@requires_auth
def dashboard():
    """Renders the main dashboard page with data for the selected date."""
    selected_date_str = request.args.get('date', date.today().isoformat())
    try:
        selected_date = date.fromisoformat(selected_date_str)
    except ValueError:
        selected_date = date.today()

    is_today = (selected_date == date.today())
    
    conn = dm.get_db_connection()

    # SQLクエリを修正し、COALESCEを使用して表示用URLを決定する
    plant_list_query = """
        SELECT
            mp.managed_plant_id,
            mp.plant_name,
            p.genus,
            p.species,
            -- managed_plants.image_urlがあればそれを、なければplants.image_urlを使用
            COALESCE(mp.image_url, p.image_url) as display_image_url
        FROM
            managed_plants mp
        LEFT JOIN
            plants p ON mp.library_plant_id = p.plant_id
        ORDER BY
            mp.plant_name;
    """
    
    plants = conn.execute(plant_list_query).fetchall()
    
    plants_data = []
    for plant in plants:
        plant_dict = dict(plant)
        
        # 最新のセンサーデータを取得
        sensor_data = conn.execute("""
            SELECT temperature, humidity, light_lux, soil_moisture, soil_temperature1, soil_temperature2
            FROM sensor_data
            WHERE device_id = (SELECT assigned_plant_sensor_id FROM managed_plants WHERE managed_plant_id = ?)
            ORDER BY timestamp DESC
            LIMIT 1
        """, (plant_dict['managed_plant_id'],)).fetchone()
        plant_dict['sensors'] = {'primary': dict(sensor_data) if sensor_data else {}}

        # 最新の分析データを取得
        analysis = conn.execute("""
            SELECT growth_period, watering_advice, watering_status
            FROM daily_plant_analysis
            WHERE managed_plant_id = ? AND analysis_date <= ?
            ORDER BY analysis_date DESC
            LIMIT 1
        """, (plant_dict['managed_plant_id'], selected_date)).fetchone()
        plant_dict['analysis'] = dict(analysis) if analysis else {}
        
        plants_data.append(plant_dict)

    # グラフ表示用のSwitchBotデバイスを取得
    switchbots_for_chart = conn.execute("SELECT device_id, device_name FROM devices WHERE device_type LIKE 'switchbot_%'").fetchall()

    conn.close()

    return render_template('dashboard.html',
                           plants_data=plants_data,
                           switchbots_for_chart=switchbots_for_chart,
                           selected_date=selected_date.isoformat(),
                           is_today=is_today)

@dashboard_bp.route('/plant/<managed_plant_id>')
@requires_auth
def plant_detail(managed_plant_id):
    """個別の植物詳細ページを表示する"""
    conn = dm.get_db_connection()

    # プラントの基本情報を取得 (managed_plants.image_urlを優先)
    plant_info_query = """
        SELECT
            mp.managed_plant_id, mp.plant_name, mp.library_plant_id,
            mp.assigned_plant_sensor_id, mp.assigned_switchbot_id,
            COALESCE(mp.image_url, p.image_url) as display_image_url,
            p.*
        FROM managed_plants mp
        LEFT JOIN plants p ON mp.library_plant_id = p.plant_id
        WHERE mp.managed_plant_id = ?
    """
    plant_row = conn.execute(plant_info_query, (managed_plant_id,)).fetchone()

    if plant_row is None:
        conn.close()
        abort(404, description="Plant not found")
        
    today_str = date.today().isoformat()
    plant_data = get_plant_centric_data(today_str)
    
    # このままだと全プラントのデータを取ってしまうので、特定のプラントだけをフィルタリング
    plant = next((p for p in plant_data if p['managed_plant_id'] == managed_plant_id), None)
    # plant_dataにはライブラリ情報が含まれていないため、マージする
    if plant:
        plant.update(dict(plant_row))

    # 日毎の履歴を取得
    daily_history = conn.execute("""
        SELECT * FROM daily_plant_analysis
        WHERE managed_plant_id = ?
        ORDER BY analysis_date DESC
    """, (managed_plant_id,)).fetchall()

    conn.close()

    if plant is None:
        abort(404, description="Plant data could not be loaded")

    return render_template('plant_detail.html', 
                           plant=plant, 
                           daily_history=daily_history,
                           active_page='dashboard',
                           today_date=today_str)


@dashboard_bp.route('/api/history/<device_id>')
@requires_auth
def api_history(device_id):
    """デバイスの履歴データと、関連する植物の閾値を返すAPI"""
    period = request.args.get('period', '24h')
    end_date_str = request.args.get('date', date.today().isoformat())
    
    conn = dm.get_db_connection()

    # Find the managed plant associated with this device to get thresholds
    managed_plant = conn.execute("""
        SELECT mp.managed_plant_id
        FROM managed_plants mp
        WHERE mp.assigned_plant_sensor_id = ? OR mp.assigned_switchbot_id = ?
        LIMIT 1
    """, (device_id, device_id)).fetchone()

    thresholds = {}
    if managed_plant:
        thresholds_row = conn.execute("""
            SELECT
                p.lethal_temp_high, p.lethal_temp_low,
                p.growing_fast_temp_high, p.growing_fast_temp_low,
                p.growing_slow_temp_high, p.growing_slow_temp_low,
                p.hot_dormancy_temp_high, p.hot_dormancy_temp_low,
                p.cold_dormancy_temp_high, p.cold_dormancy_temp_low
            FROM plants p
            JOIN managed_plants mp ON p.plant_id = mp.library_plant_id
            WHERE mp.managed_plant_id = ?
        """, (managed_plant['managed_plant_id'],)).fetchone()
        if thresholds_row:
            thresholds = dict(thresholds_row)
    
    end_datetime = f"{end_date_str} 23:59:59"

    if period == '24h':
        query = """
            SELECT timestamp, temperature, humidity, light_lux, soil_moisture,
                   soil_temperature1, soil_temperature2,
                   capacitance_ch1, capacitance_ch2, capacitance_ch3, capacitance_ch4
            FROM sensor_data
            WHERE device_id = ? AND date(timestamp) = ?
            ORDER BY timestamp ASC
        """
        history = conn.execute(query, (device_id, end_date_str)).fetchall()
    else:
        if period == '7d':
            time_modifier = "'-7 days'"
            group_by_clause = "GROUP BY strftime('%Y-%m-%d %H', timestamp)"
            select_timestamp = "strftime('%Y-%m-%d %H:00:00', timestamp) as timestamp"
        elif period == '30d':
            time_modifier = "'-1 month'"
            group_by_clause = "GROUP BY strftime('%Y-%m-%d', timestamp), CAST(strftime('%H', timestamp) / 6 AS INTEGER)"
            select_timestamp = "strftime('%Y-%m-%d', timestamp) || ' ' || printf('%02d:00:00', (CAST(strftime('%H', timestamp) AS INTEGER) / 6) * 6) as timestamp"
        elif period == '1y':
            time_modifier = "'-1 year'"
            group_by_clause = "GROUP BY date(timestamp)"
            select_timestamp = "strftime('%Y-%m-%d 00:00:00', timestamp) as timestamp"
        else: # Default to 7d
            time_modifier = "'-7 days'"
            group_by_clause = "GROUP BY strftime('%Y-%m-%d %H', timestamp)"
            select_timestamp = "strftime('%Y-%m-%d %H:00:00', timestamp) as timestamp"

        query = f"""
            SELECT
                {select_timestamp},
                AVG(temperature) as temperature,
                MAX(temperature) as temperature_max,
                MIN(temperature) as temperature_min,
                AVG(humidity) as humidity,
                MAX(humidity) as humidity_max,
                MIN(humidity) as humidity_min,
                AVG(light_lux) as light_lux,
                MAX(light_lux) as light_lux_max,
                MIN(light_lux) as light_lux_min,
                AVG(soil_moisture) as soil_moisture,
                MAX(soil_moisture) as soil_moisture_max,
                MIN(soil_moisture) as soil_moisture_min,
                AVG(soil_temperature1) as soil_temperature1,
                MAX(soil_temperature1) as soil_temperature1_max,
                MIN(soil_temperature1) as soil_temperature1_min,
                AVG(soil_temperature2) as soil_temperature2,
                MAX(soil_temperature2) as soil_temperature2_max,
                MIN(soil_temperature2) as soil_temperature2_min,
                AVG(capacitance_ch1) as capacitance_ch1,
                AVG(capacitance_ch2) as capacitance_ch2,
                AVG(capacitance_ch3) as capacitance_ch3,
                AVG(capacitance_ch4) as capacitance_ch4
            FROM sensor_data
            WHERE device_id = ? AND timestamp BETWEEN datetime(?, {time_modifier}) AND ?
            {group_by_clause}
            ORDER BY timestamp ASC
        """
        history = conn.execute(query, (device_id, end_datetime, end_datetime)).fetchall()
        
    conn.close()
    
    response_data = {
        "history": [dict(row) for row in history],
        "thresholds": thresholds
    }
    
    return jsonify(response_data)


@dashboard_bp.route('/api/plant-analysis-history/<managed_plant_id>')
@requires_auth
def api_plant_analysis_history(managed_plant_id):
    """
    指定された管理植物の日別集計データと、関連する閾値を返すAPI。
    """
    period = request.args.get('period', '7d')
    end_date_str = request.args.get('date', date.today().isoformat())
    conn = dm.get_db_connection()

    # Get plant library thresholds
    thresholds_row = conn.execute("""
        SELECT
            p.lethal_temp_high, p.lethal_temp_low,
            p.growing_fast_temp_high, p.growing_fast_temp_low,
            p.growing_slow_temp_high, p.growing_slow_temp_low,
            p.hot_dormancy_temp_high, p.hot_dormancy_temp_low,
            p.cold_dormancy_temp_high, p.cold_dormancy_temp_low
        FROM plants p
        JOIN managed_plants mp ON p.plant_id = mp.library_plant_id
        WHERE mp.managed_plant_id = ?
    """, (managed_plant_id,)).fetchone()
    
    thresholds = dict(thresholds_row) if thresholds_row else {}

    # 期間に応じて開始日を計算
    end_date = date.fromisoformat(end_date_str)
    if period == '7d':
        start_date = end_date - timedelta(days=6)
    elif period == '30d':
        start_date = end_date - timedelta(days=29)
    elif period == '1y':
        start_date = end_date - timedelta(days=364)
    else: # Default
        start_date = end_date - timedelta(days=6)
    
    start_date_str = start_date.strftime('%Y-%m-%d')

    # daily_plant_analysisから集計済みデータを取得
    query = """
        SELECT
            analysis_date,
            daily_temp_max, daily_temp_min, daily_temp_ave,
            daily_humidity_max, daily_humidity_min, daily_humidity_ave,
            daily_light_max, daily_light_min, daily_light_ave,
            daily_soil_moisture_max, daily_soil_moisture_min, daily_soil_moisture_ave,
            daily_soil_temp1_max, daily_soil_temp1_min, daily_soil_temp1_ave,
            daily_soil_temp2_max, daily_soil_temp2_min, daily_soil_temp2_ave
        FROM daily_plant_analysis
        WHERE managed_plant_id = ? AND analysis_date BETWEEN ? AND ?
        ORDER BY analysis_date ASC
    """
    
    history = conn.execute(query, (managed_plant_id, start_date_str, end_date_str)).fetchall()
    conn.close()
    
    response_data = {
        "history": [dict(row) for row in history],
        "thresholds": thresholds
    }
    
    return jsonify(response_data)


@dashboard_bp.route('/api/plants/<managed_plant_id>/observation/parse', methods=['POST'])
@requires_auth
def api_observation_parse(managed_plant_id):
    """自由テキストをClaude APIで解析して観察フィールドに変換する"""
    data = request.json
    text = (data.get('text') or '').strip()
    if not text:
        return jsonify({'success': False, 'message': 'テキストを入力してください。'}), 400

    api_key = current_app.config.get('ANTHROPIC_API_KEY')
    if not api_key:
        return jsonify({'success': False, 'message': 'APIキーが設定されていません。'}), 500

    prompt = f"""以下の植物観察メモを解析し、JSON形式のみで返してください。説明や補足は不要です。

フィールド定義（すべて true/false または文字列）:
- event_new_bud: 芽が出た・新しい成長点が見えた (true/false)
- event_leaves_dropped: 葉が落ちた・葉が枯れ落ちた (true/false)
- event_flower_stem: 花の茎・花芽の茎が出てきた (true/false)
- event_flowering: 花が咲いた・開花した (true/false)
- event_offset_pup: 子株・脇芽・ランナーが出た (true/false)
- watered: 水やりをした (true/false)
- fertilized: 肥料を与えた (true/false)
- repotted: 植え替えをした (true/false)
- pruned: 剪定・トリミングをした (true/false)
- pest_detected: 検出した害虫名（日本語）、いなければ null

観察メモ: {text}

JSONのみ返してください:"""

    try:
        api_url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json"
        }
        payload = {
            "model": "claude-sonnet-4-6",
            "max_tokens": 512,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": prompt}]
        }
        with httpx.Client(timeout=30.0) as client:
            response = client.post(api_url, headers=headers, json=payload)
            response.raise_for_status()
            result = response.json()

        content = result['content'][0]['text'].strip()
        # コードブロック除去
        if content.startswith("```json"):
            content = content[7:]
        elif content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

        parsed = json.loads(content)
        return jsonify({'success': True, 'parsed': parsed})

    except Exception as e:
        logger.error(f"Observation parse error: {e}")
        return jsonify({'success': False, 'message': f'AI解析中にエラーが発生しました: {str(e)}'}), 500


def _save_obs_images(files):
    """観察記録の画像ファイルを保存してURLリストを返す（最大3枚）"""
    obs_folder = os.path.join(current_app.root_path, 'static', 'uploads', 'observation_images')
    os.makedirs(obs_folder, exist_ok=True)
    allowed = current_app.config.get('ALLOWED_EXTENSIONS', {'png', 'jpg', 'jpeg', 'gif'})
    urls = []
    for f in files[:3]:
        if not f or not f.filename:
            continue
        ext = f.filename.rsplit('.', 1)[-1].lower() if '.' in f.filename else ''
        if ext not in allowed:
            continue
        filename = f"obs_{uuid.uuid4().hex[:12]}.{ext}"
        f.save(os.path.join(obs_folder, filename))
        urls.append(url_for('static', filename=f'uploads/observation_images/{filename}'))
    return urls


@dashboard_bp.route('/api/plants/<managed_plant_id>/observation', methods=['POST'])
@requires_auth
def api_observation_save(managed_plant_id):
    """観察記録をDBに保存する（multipart/form-data）"""
    form = request.form
    observed_at = form.get('observed_at') or date.today().isoformat()

    image_files = request.files.getlist('obs-image-upload')
    image_urls = _save_obs_images(image_files)

    conn = dm.get_db_connection()
    try:
        cursor = conn.execute("""
            INSERT INTO plant_observations
                (managed_plant_id, observed_at,
                 event_new_bud, event_leaves_dropped, event_flower_stem,
                 event_flowering, event_offset_pup,
                 watered, fertilized, repotted, pruned,
                 pest_detected, notes, observation_images)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            managed_plant_id,
            observed_at,
            1 if form.get('event_new_bud') else 0,
            1 if form.get('event_leaves_dropped') else 0,
            1 if form.get('event_flower_stem') else 0,
            1 if form.get('event_flowering') else 0,
            1 if form.get('event_offset_pup') else 0,
            1 if form.get('watered') else 0,
            1 if form.get('fertilized') else 0,
            1 if form.get('repotted') else 0,
            1 if form.get('pruned') else 0,
            form.get('pest_detected') or None,
            form.get('notes') or None,
            json.dumps(image_urls, ensure_ascii=False)
        ))
        conn.commit()
        new_id = cursor.lastrowid
        return jsonify({'success': True, 'id': new_id})
    except Exception as e:
        logger.error(f"Observation save error: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500
    finally:
        conn.close()


@dashboard_bp.route('/api/plants/<managed_plant_id>/observations', methods=['GET'])
@requires_auth
def api_observations_list(managed_plant_id):
    """観察履歴一覧を返す（year/month で月フィルタ可能）"""
    year  = request.args.get('year',  type=int)
    month = request.args.get('month', type=int)

    if year and month:
        month_prefix = f"{year:04d}-{month:02d}"
    else:
        today = date.today()
        month_prefix = f"{today.year:04d}-{today.month:02d}"

    conn = dm.get_db_connection()
    rows = conn.execute("""
        SELECT id, observed_at,
               event_new_bud, event_leaves_dropped, event_flower_stem,
               event_flowering, event_offset_pup,
               watered, fertilized, repotted, pruned,
               pest_detected, notes, observation_images, created_at
        FROM plant_observations
        WHERE managed_plant_id = ? AND observed_at LIKE ?
        ORDER BY observed_at DESC, created_at DESC
    """, (managed_plant_id, f"{month_prefix}%")).fetchall()
    conn.close()
    result = []
    for r in rows:
        obs = dict(r)
        obs['observation_images'] = json.loads(obs.get('observation_images') or '[]')
        result.append(obs)
    return jsonify({'success': True, 'observations': result})


@dashboard_bp.route('/api/plants/<managed_plant_id>/observation-months', methods=['GET'])
@requires_auth
def api_observation_months(managed_plant_id):
    """観察記録のある年月一覧を返す（ナビゲーション用）"""
    conn = dm.get_db_connection()
    rows = conn.execute("""
        SELECT DISTINCT substr(observed_at, 1, 7) as ym
        FROM plant_observations
        WHERE managed_plant_id = ?
        ORDER BY ym DESC
    """, (managed_plant_id,)).fetchall()
    conn.close()
    return jsonify({'success': True, 'months': [r['ym'] for r in rows]})


@dashboard_bp.route('/observations')
@requires_auth
def observations_page():
    """全植物の観察記録一覧ページ"""
    conn = dm.get_db_connection()
    plants = conn.execute(
        "SELECT managed_plant_id, plant_name FROM managed_plants ORDER BY plant_name"
    ).fetchall()
    conn.close()
    return render_template('observations.html', plants=plants, active_page='observations')


@dashboard_bp.route('/api/observations')
@requires_auth
def api_all_observations():
    """全植物の観察記録を時系列で返すAPI"""
    limit = request.args.get('limit', 50, type=int)
    plant_id = request.args.get('managed_plant_id', '')

    conn = dm.get_db_connection()
    if plant_id:
        rows = conn.execute("""
            SELECT po.*,
                   mp.plant_name,
                   COALESCE(mp.image_url, p.image_url) as plant_image_url
            FROM plant_observations po
            JOIN managed_plants mp ON po.managed_plant_id = mp.managed_plant_id
            LEFT JOIN plants p ON mp.library_plant_id = p.plant_id
            WHERE po.managed_plant_id = ?
            ORDER BY po.observed_at DESC, po.created_at DESC
            LIMIT ?
        """, (plant_id, limit)).fetchall()
    else:
        rows = conn.execute("""
            SELECT po.*,
                   mp.plant_name,
                   COALESCE(mp.image_url, p.image_url) as plant_image_url
            FROM plant_observations po
            JOIN managed_plants mp ON po.managed_plant_id = mp.managed_plant_id
            LEFT JOIN plants p ON mp.library_plant_id = p.plant_id
            ORDER BY po.observed_at DESC, po.created_at DESC
            LIMIT ?
        """, (limit,)).fetchall()
    conn.close()

    result = []
    for r in rows:
        obs = dict(r)
        obs['observation_images'] = json.loads(obs.get('observation_images') or '[]')
        result.append(obs)
    return jsonify({'success': True, 'observations': result})


@dashboard_bp.route('/bulk-observation')
@requires_auth
def bulk_observation():
    """一括観察記録入力ページ"""
    conn = dm.get_db_connection()
    plants = conn.execute("""
        SELECT
            mp.managed_plant_id,
            mp.plant_name,
            p.genus,
            p.species,
            COALESCE(mp.image_url, p.image_url) as display_image_url
        FROM managed_plants mp
        LEFT JOIN plants p ON mp.library_plant_id = p.plant_id
        ORDER BY mp.plant_name
    """).fetchall()
    conn.close()
    today_str = date.today().isoformat()
    return render_template('bulk_observation.html',
                           plants=[dict(p) for p in plants],
                           today_date=today_str,
                           active_page='dashboard')


@dashboard_bp.route('/api/observations/bulk', methods=['POST'])
@requires_auth
def api_observations_bulk():
    """複数植物の観察記録を一括保存する"""
    data = request.json
    if not data:
        return jsonify({'success': False, 'message': 'データがありません。'}), 400

    observed_at = data.get('observed_at') or date.today().isoformat()
    plants = data.get('plants', [])

    if not plants:
        return jsonify({'success': False, 'message': '保存する記録がありません。'}), 400

    conn = dm.get_db_connection()
    saved_count = 0
    try:
        for plant_record in plants:
            managed_plant_id = plant_record.get('managed_plant_id')
            if not managed_plant_id:
                continue

            # 少なくとも1つのフラグがtrueの場合のみ保存
            fields = ['watered', 'fertilized', 'repotted', 'pruned',
                      'event_new_bud', 'event_leaves_dropped', 'event_flower_stem',
                      'event_flowering', 'event_offset_pup']
            if not any(plant_record.get(f) for f in fields):
                continue

            conn.execute("""
                INSERT INTO plant_observations
                    (managed_plant_id, observed_at,
                     event_new_bud, event_leaves_dropped, event_flower_stem,
                     event_flowering, event_offset_pup,
                     watered, fertilized, repotted, pruned,
                     pest_detected, notes, observation_images)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, '[]')
            """, (
                managed_plant_id,
                observed_at,
                1 if plant_record.get('event_new_bud') else 0,
                1 if plant_record.get('event_leaves_dropped') else 0,
                1 if plant_record.get('event_flower_stem') else 0,
                1 if plant_record.get('event_flowering') else 0,
                1 if plant_record.get('event_offset_pup') else 0,
                1 if plant_record.get('watered') else 0,
                1 if plant_record.get('fertilized') else 0,
                1 if plant_record.get('repotted') else 0,
                1 if plant_record.get('pruned') else 0,
            ))
            saved_count += 1

        conn.commit()
        return jsonify({'success': True, 'saved_count': saved_count})
    except Exception as e:
        logger.error(f"Bulk observation save error: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500
    finally:
        conn.close()


@dashboard_bp.route('/stream')
@requires_auth
def stream():
    """リアルタイムデータ配信用エンドポイント"""
    def event_stream():
        last_data_json = ""
        while True:
            today_str = date.today().isoformat()
            plants_data = get_plant_centric_data(today_str)
            
            current_data_json = json.dumps(plants_data, default=str)
            
            if current_data_json != last_data_json:
                yield f"data: {current_data_json}\n\n"
                last_data_json = current_data_json
            
            time.sleep(5)
            
    return Response(event_stream(), mimetype='text/event-stream')
