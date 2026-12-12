# plant_dashboard/config.py

import logging
import os

# --- 全般設定 ---
# プロジェクトのベースディレクトリ
BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# --- Claude APIキー ---
# 環境変数 'ANTHROPIC_API_KEY' から読み込む
ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY')

# --- モバイルアプリ向け API (/api/v1) ---
# Bearer トークン。未設定のときは /api/v1 へのリクエストをすべて拒否する。
API_TOKEN = os.environ.get('API_TOKEN')
# 観察メモの解析に使う Claude のモデル
ANTHROPIC_OBSERVATION_MODEL = os.environ.get('ANTHROPIC_OBSERVATION_MODEL', 'claude-opus-5-5')
# DB の日時はタイムゾーンなしの現地時刻（JST）で保存されている。API ではこのずれを付けて返す。
API_TIMEZONE_NAME = os.environ.get('API_TIMEZONE_NAME', 'Asia/Tokyo')
API_UTC_OFFSET_HOURS = float(os.environ.get('API_UTC_OFFSET_HOURS', '9'))
# 警告（/api/v1/alerts）：この時間より長く測定値が届かなければ「センサーの途絶」
API_ALERT_SENSOR_STALE_HOURS = float(os.environ.get('API_ALERT_SENSOR_STALE_HOURS', '3'))
# 警告：センサーの電池がこの値（%）未満なら「電池の残量」
API_ALERT_BATTERY_LOW_PERCENT = int(os.environ.get('API_ALERT_BATTERY_LOW_PERCENT', '20'))

# --- ログ設定 ---
LOG_LEVEL = logging.INFO # loggingモジュールの定数を使用
LOG_FILE_PATH = os.path.join(BASE_DIR, 'logs', 'plant_dashboard.log')
ERROR_LOG_PATH = os.path.join(BASE_DIR, 'logs', 'error.log')
# ログディレクトリがなければ作成
os.makedirs(os.path.join(BASE_DIR, 'logs'), exist_ok=True)

# --- データベース設定 ---
DATABASE_PATH = os.path.join(BASE_DIR, 'data', 'plant_monitor.db')

# --- Webアプリケーション設定 ---
SECRET_KEY = os.environ.get('SECRET_KEY', 'a-very-secret-key-for-dev')
DEBUG = False

# Basic認証設定
BASIC_AUTH_USERNAME = 'admin'
BASIC_AUTH_PASSWORD = 'plant'
BASIC_AUTH_FORCE = True # アプリ全体でBasic認証を有効にする

# 画像アップロード設定
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads', 'plant_images')
OBSERVATION_IMAGE_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads', 'observation_images')
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB

# --- BLE設定 ---
# 注意: このUUIDはカスタムプラントセンサーに合わせてください
TARGET_SERVICE_UUID = "6a3b2c1d-4e5f-6a7b-8c9d-e0f123456789"

# 接続タイムアウト設定
BLE_SCAN_TIMEOUT = 10.0  # デバイススキャンのタイムアウト(秒)
BLE_CONNECT_TIMEOUT = 15.0  # 接続のタイムアウト(秒)
BLE_OPERATION_TIMEOUT = 20.0  # センサーデータ取得/コマンド送信のタイムアウト(秒)

# リトライ設定
RECONNECT_ATTEMPTS = 2  # 再接続試行回数
RECONNECT_DELAY_BASE = 4.0  # 秒単位、指数関数的に増加 (2, 4, 8...)
BLE_OPERATION_RETRY_ATTEMPTS = 2  # センサーデータ取得/コマンド送信のリトライ回数
BLE_OPERATION_RETRY_DELAY = 1.0  # リトライ間の待機時間(秒)

# --- デーモン設定 ---
# データ取得間隔(秒)。バッテリー消費を考慮し、5分(300秒)を推奨
DATA_FETCH_INTERVAL = 60
# 植物の状態分析デーモンの実行間隔(秒)
PLANT_ANALYZER_INTERVAL = 3600 # 1時間
# Webアプリからデーモンへのコマンド連携用パイプ
COMMAND_PIPE_PATH = "/tmp/plant_dashboard_cmd_pipe.jsonl"

FDC1004_CHANNEL_COUNT = 4  # FDC1004は4チャネルまで対応