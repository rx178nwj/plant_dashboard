# plant_dashboard/database.py

import sqlite3
import os
import logging
from config import DATABASE_PATH

logger = logging.getLogger(__name__)

def get_db_connection():
    """
    データベース接続を取得する。
    WALモードを有効にし、タイムアウトを設定して複数プロセスからの同時アクセスに対応。
    """
    os.makedirs(os.path.dirname(DATABASE_PATH), exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row

    # WALモードを有効化（複数プロセスからの同時読み書きを改善）
    conn.execute("PRAGMA journal_mode=WAL")
    # 同期モードを調整（パフォーマンスと安全性のバランス）
    conn.execute("PRAGMA synchronous=NORMAL")
    # Busy timeoutを設定（ロック時の待機時間）
    conn.execute("PRAGMA busy_timeout=30000")

    return conn

def migrate_db_schema(cursor):
    """Ensures all tables have the latest schema by adding missing columns."""
    logger.info("Checking database schema...")
    
    # --- Migrate managed_plants table ---
    cursor.execute("PRAGMA table_info(managed_plants)")
    managed_columns = [row['name'] for row in cursor.fetchall()]
    
    managed_new_columns = {
        'soil_moisture_dry_threshold_voltage': 'REAL',
        'soil_moisture_wet_threshold_voltage': 'REAL',
        'watering_days_fast_growth': 'INTEGER',
        'watering_days_slow_growth': 'INTEGER',
        'watering_days_hot_dormancy': 'INTEGER',
        'watering_days_cold_dormancy': 'INTEGER',
        'image_url': 'TEXT'
    }
    
    for col_name, col_type in managed_new_columns.items():
        if col_name not in managed_columns:
            try:
                cursor.execute(f"ALTER TABLE managed_plants ADD COLUMN {col_name} {col_type}")
                logger.info(f"Added column '{col_name}' to 'managed_plants' table.")
            except sqlite3.OperationalError as e:
                logger.error(f"Failed to add column '{col_name}' to 'managed_plants' table: {e}")

    # --- Migrate daily_plant_analysis table ---
    cursor.execute("PRAGMA table_info(daily_plant_analysis)")
    analysis_columns = [row['name'] for row in cursor.fetchall()]
    if 'watering_status' not in analysis_columns:
        try:
            cursor.execute("ALTER TABLE daily_plant_analysis ADD COLUMN watering_status TEXT")
            logger.info("Added column 'watering_status' to 'daily_plant_analysis' table.")
        except sqlite3.OperationalError as e:
            logger.error(f"Failed to add column 'watering_status' to 'daily_plant_analysis' table: {e}")

    # Add soil_temperature1-4 and capacitance_ch1-4 columns to daily_plant_analysis
    analysis_new_columns = {
        'daily_soil_temp1_max': 'REAL',
        'daily_soil_temp1_min': 'REAL',
        'daily_soil_temp1_ave': 'REAL',
        'daily_soil_temp2_max': 'REAL',
        'daily_soil_temp2_min': 'REAL',
        'daily_soil_temp2_ave': 'REAL',
        'daily_soil_temp3_max': 'REAL',
        'daily_soil_temp3_min': 'REAL',
        'daily_soil_temp3_ave': 'REAL',
        'daily_soil_temp4_max': 'REAL',
        'daily_soil_temp4_min': 'REAL',
        'daily_soil_temp4_ave': 'REAL',
        'daily_capacitance_ch1_max': 'REAL',
        'daily_capacitance_ch1_min': 'REAL',
        'daily_capacitance_ch1_ave': 'REAL',
        'daily_capacitance_ch2_max': 'REAL',
        'daily_capacitance_ch2_min': 'REAL',
        'daily_capacitance_ch2_ave': 'REAL',
        'daily_capacitance_ch3_max': 'REAL',
        'daily_capacitance_ch3_min': 'REAL',
        'daily_capacitance_ch3_ave': 'REAL',
        'daily_capacitance_ch4_max': 'REAL',
        'daily_capacitance_ch4_min': 'REAL',
        'daily_capacitance_ch4_ave': 'REAL',
        'daily_ex_temperature_max': 'REAL',
        'daily_ex_temperature_min': 'REAL',
        'daily_ex_temperature_ave': 'REAL',
    }
    for col_name, col_type in analysis_new_columns.items():
        if col_name not in analysis_columns:
            try:
                cursor.execute(f"ALTER TABLE daily_plant_analysis ADD COLUMN {col_name} {col_type}")
                logger.info(f"Added column '{col_name}' to 'daily_plant_analysis' table.")
            except sqlite3.OperationalError as e:
                logger.error(f"Failed to add column '{col_name}' to 'daily_plant_analysis' table: {e}")

    # --- Migrate sensor_data table for v2 device support (PlantMonitor_30) ---
    cursor.execute("PRAGMA table_info(sensor_data)")
    sensor_columns = [row['name'] for row in cursor.fetchall()]

    sensor_new_columns = {
        'soil_temperature1': 'REAL',
        'soil_temperature2': 'REAL',
        'soil_temperature3': 'REAL',
        'soil_temperature4': 'REAL',
        'ex_temperature': 'REAL',
        'capacitance_ch1': 'REAL',
        'capacitance_ch2': 'REAL',
        'capacitance_ch3': 'REAL',
        'capacitance_ch4': 'REAL',
        'data_version': 'INTEGER'
    }

    for col_name, col_type in sensor_new_columns.items():
        if col_name not in sensor_columns:
            try:
                cursor.execute(f"ALTER TABLE sensor_data ADD COLUMN {col_name} {col_type}")
                logger.info(f"Added column '{col_name}' to 'sensor_data' table.")
            except sqlite3.OperationalError as e:
                logger.error(f"Failed to add column '{col_name}' to 'sensor_data' table: {e}")

    # --- Migrate devices table for v2 device support ---
    cursor.execute("PRAGMA table_info(devices)")
    device_columns = [row['name'] for row in cursor.fetchall()]

    if 'data_version' not in device_columns:
        try:
            cursor.execute("ALTER TABLE devices ADD COLUMN data_version INTEGER")
            logger.info("Added column 'data_version' to 'devices' table.")
        except sqlite3.OperationalError as e:
            logger.error(f"Failed to add column 'data_version' to 'devices' table: {e}")

    # --- Create / migrate plant_observations table ---
    cursor.execute("PRAGMA table_info(plant_observations)")
    obs_cols = [row['name'] for row in cursor.fetchall()]
    # Drop and recreate if old schema detected (no data yet)
    if obs_cols and ('health_status' in obs_cols or 'growth_activity' in obs_cols):
        cursor.execute("DROP TABLE plant_observations")
        obs_cols = []
    if obs_cols and 'observation_images' not in obs_cols:
        cursor.execute("ALTER TABLE plant_observations ADD COLUMN observation_images TEXT DEFAULT '[]'")
    if not obs_cols:
        cursor.execute("""
            CREATE TABLE plant_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                managed_plant_id TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                event_new_bud INTEGER DEFAULT 0,
                event_leaves_dropped INTEGER DEFAULT 0,
                event_flower_stem INTEGER DEFAULT 0,
                event_flowering INTEGER DEFAULT 0,
                event_offset_pup INTEGER DEFAULT 0,
                watered INTEGER DEFAULT 0,
                fertilized INTEGER DEFAULT 0,
                repotted INTEGER DEFAULT 0,
                pruned INTEGER DEFAULT 0,
                pest_detected TEXT,
                notes TEXT,
                observation_images TEXT DEFAULT '[]',
                created_at TEXT DEFAULT (datetime('now','localtime')),
                FOREIGN KEY (managed_plant_id) REFERENCES managed_plants(managed_plant_id)
            )
        """)

    # API v1: 再送しても二重登録しないための client_request_id（NULL は重複扱いしない）
    cursor.execute("PRAGMA table_info(plant_observations)")
    obs_cols = [row['name'] for row in cursor.fetchall()]
    if 'client_request_id' not in obs_cols:
        cursor.execute("ALTER TABLE plant_observations ADD COLUMN client_request_id TEXT")
        logger.info("Added column 'client_request_id' to 'plant_observations' table.")
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_plant_observations_client_request_id "
        "ON plant_observations(client_request_id)"
    )

    # センサーごとの最新値・期間の取得を速くする。
    # インデックスが無いと、植物1件ごとに sensor_data 全体（数十万行）を読むことになる。
    # 既存の DB に初めて作るときは、行数に応じて数秒かかる（約 75 万行で約 3 秒）。
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_sensor_data_device_timestamp "
        "ON sensor_data(device_id, timestamp)"
    )


def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()

    # --- Table Creations ---
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS devices (device_id TEXT PRIMARY KEY, device_name TEXT NOT NULL, mac_address TEXT UNIQUE NOT NULL, last_seen DATETIME, battery_level INTEGER, data_version INTEGER, connection_status TEXT DEFAULT 'disconnected', device_type TEXT NOT NULL DEFAULT 'plant_sensor');
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sensor_data (id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP, temperature REAL, humidity REAL, light_lux REAL, soil_moisture REAL, soil_temperature1 REAL, soil_temperature2 REAL, soil_temperature3 REAL, soil_temperature4 REAL, ex_temperature REAL, capacitance_ch1 REAL, capacitance_ch2 REAL, capacitance_ch3 REAL, capacitance_ch4 REAL, data_version INTEGER, FOREIGN KEY (device_id) REFERENCES devices(device_id));
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS system_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, log_level TEXT, message TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP);
    """)
    
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS plants (
        plant_id TEXT PRIMARY KEY, genus TEXT, species TEXT, variety TEXT, 
        image_url TEXT, origin_country TEXT, origin_region TEXT, monthly_temps_json TEXT, 
        growing_fast_temp_high REAL, growing_fast_temp_low REAL, 
        growing_slow_temp_high REAL, growing_slow_temp_low REAL, 
        hot_dormancy_temp_high REAL, hot_dormancy_temp_low REAL, 
        cold_dormancy_temp_high REAL, cold_dormancy_temp_low REAL, 
        lethal_temp_high REAL, lethal_temp_low REAL, 
        watering_growing TEXT, watering_slow_growing TEXT, watering_hot_dormancy TEXT, watering_cold_dormancy TEXT
    );
    """)
    
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS managed_plants (
        managed_plant_id TEXT PRIMARY KEY,
        plant_name TEXT NOT NULL,
        library_plant_id TEXT, 
        assigned_plant_sensor_id TEXT,
        assigned_switchbot_id TEXT,
        soil_moisture_dry_threshold_voltage REAL,
        soil_moisture_wet_threshold_voltage REAL,
        watering_days_fast_growth INTEGER,
        watering_days_slow_growth INTEGER,
        watering_days_hot_dormancy INTEGER,
        watering_days_cold_dormancy INTEGER,
        image_url TEXT,
        FOREIGN KEY (library_plant_id) REFERENCES plants(plant_id),
        FOREIGN KEY (assigned_plant_sensor_id) REFERENCES devices(device_id),
        FOREIGN KEY (assigned_switchbot_id) REFERENCES devices(device_id)
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS daily_plant_analysis (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        managed_plant_id TEXT NOT NULL,
        analysis_date DATE NOT NULL,
        daily_temp_max REAL,
        daily_temp_min REAL,
        daily_temp_ave REAL,
        daily_humidity_max REAL,
        daily_humidity_min REAL,
        daily_humidity_ave REAL,
        daily_light_max REAL,
        daily_light_min REAL,
        daily_light_ave REAL,
        daily_soil_moisture_max REAL,
        daily_soil_moisture_min REAL,
        daily_soil_moisture_ave REAL,
        daily_soil_temp1_max REAL,
        daily_soil_temp1_min REAL,
        daily_soil_temp1_ave REAL,
        daily_soil_temp2_max REAL,
        daily_soil_temp2_min REAL,
        daily_soil_temp2_ave REAL,
        daily_soil_temp3_max REAL,
        daily_soil_temp3_min REAL,
        daily_soil_temp3_ave REAL,
        daily_soil_temp4_max REAL,
        daily_soil_temp4_min REAL,
        daily_soil_temp4_ave REAL,
        daily_capacitance_ch1_max REAL,
        daily_capacitance_ch1_min REAL,
        daily_capacitance_ch1_ave REAL,
        daily_capacitance_ch2_max REAL,
        daily_capacitance_ch2_min REAL,
        daily_capacitance_ch2_ave REAL,
        daily_capacitance_ch3_max REAL,
        daily_capacitance_ch3_min REAL,
        daily_capacitance_ch3_ave REAL,
        daily_capacitance_ch4_max REAL,
        daily_capacitance_ch4_min REAL,
        daily_capacitance_ch4_ave REAL,
        daily_ex_temperature_max REAL,
        daily_ex_temperature_min REAL,
        daily_ex_temperature_ave REAL,
        daily_watering_events INTEGER,
        daily_watering_volume REAL,
        daily_watering_duration INTEGER,
        growth_period TEXT,
        survival_limit_status TEXT,
        watering_status TEXT,
        watering_advice TEXT,
        analysis_log TEXT,
        UNIQUE(managed_plant_id, analysis_date),
        FOREIGN KEY (managed_plant_id) REFERENCES managed_plants(managed_plant_id)
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS plant_observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        managed_plant_id TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        event_new_bud INTEGER DEFAULT 0,
        event_leaves_dropped INTEGER DEFAULT 0,
        event_flower_stem INTEGER DEFAULT 0,
        event_flowering INTEGER DEFAULT 0,
        event_offset_pup INTEGER DEFAULT 0,
        watered INTEGER DEFAULT 0,
        fertilized INTEGER DEFAULT 0,
        repotted INTEGER DEFAULT 0,
        pruned INTEGER DEFAULT 0,
        pest_detected TEXT,
        notes TEXT,
        observation_images TEXT DEFAULT '[]',
        created_at TEXT DEFAULT (datetime('now','localtime')),
        FOREIGN KEY (managed_plant_id) REFERENCES managed_plants(managed_plant_id)
    );
    """)

    migrate_db_schema(cursor)

    conn.commit()
    conn.close()
    logger.info("Database initialization and migration check completed.")

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    logger.info("Starting database migration...")
    conn = get_db_connection()
    cursor = conn.cursor()
    migrate_db_schema(cursor)
    conn.commit()
    conn.close()
    logger.info("Database migration finished.")
