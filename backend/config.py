"""
環境変数およびグローバル設定管理モジュール (backend/config.py)

【役割】
- .env ファイルから各種設定値をロードし、バックエンド全体（main.py, agent.py, runner.py 等）に提供する。
- Google AI Studio (API Key方式) と Google Cloud Vertex AI (ADC認証方式) の切り替え制御を行う。
"""

import os
from dotenv import load_dotenv

# .env ファイルから環境変数をロード（設定更新を即時反映できるよう override=True を指定）
load_dotenv(override=True)

# ==============================================================================
# Google GenAI / Vertex AI 認証設定
# ==============================================================================
# Google AI Studio 用の API キー (AI Studio 経由時に使用)
GOOGLE_API_KEY: str = os.getenv("GOOGLE_API_KEY", "").strip().strip('"\'')

# Vertex AI をバックエンドとして使用するかどうかのフラグ ('true', '1', 'yes' で有効化)
USE_VERTEXAI: bool = os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "false").lower() in ("true", "1", "yes")

# Vertex AI 使用時の Google Cloud プロジェクト ID
GCP_PROJECT: str = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip().strip('"\'')

# Vertex AI 使用時のリージョン (例: 'global', 'us-central1', 'asia-northeast1')
GCP_LOCATION: str = os.getenv("GOOGLE_CLOUD_LOCATION", "global").strip().strip('"\'')

# Cloud Run 実行リージョン識別子 (レスポンスヘッダ X-CloudRun-Region 表示用、ローカル既定: 'local')
CLOUD_RUN_REGION: str = os.getenv("CLOUD_RUN_REGION", "local").strip().strip('"\'')

# トラフィックログファイル蓄積の有効化フラグ (ベンチマーク時にディスクI/Oを抑制する場合は false 指定可)
TRAFFIC_CAPTURE_ENABLED: bool = os.getenv("TRAFFIC_CAPTURE_ENABLED", "true").lower() in ("true", "1", "yes")

# ==============================================================================
# チャットボット モデル & サーバー設定
# ==============================================================================
# チャットで使用するデフォルトの Gemini モデル名 (標準: gemini-3.8-flash)
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")

# Side-by-Side 比較対象として選択可能なモデルリスト
AVAILABLE_COMPARE_MODELS: list[str] = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-4-argon",
]

# FastAPI サーバーのバインドホストアドレス (デフォルト: 0.0.0.0)
HOST: str = os.getenv("HOST", "0.0.0.0")

# FastAPI サーバーのバインドポート番号 (デフォルト: 8000)
PORT: int = int(os.getenv("PORT", "8000"))

# ==============================================================================
# Shadow Testing 設定 (本番トラフィックの非同期並行評価)
# ==============================================================================
# シャドウテストの有効化フラグ
SHADOW_TEST_ENABLED: bool = os.getenv("SHADOW_TEST_ENABLED", "false").lower() in ("true", "1", "yes")

# シャドウテストで評価する候補モデル識別子
SHADOW_MODEL_ID: str = os.getenv("SHADOW_MODEL_ID", "gemini-3.8-flash")

# サンプリング率 (0.0 〜 1.0, デフォルト: 1.0 = 全件)
SHADOW_SAMPLE_RATE: float = float(os.getenv("SHADOW_SAMPLE_RATE", "1.0"))

# シャドウ推論のタイムアウト秒数
SHADOW_TIMEOUT_SEC: float = float(os.getenv("SHADOW_TIMEOUT_SEC", "30.0"))

# シャドウテストログの出力先 JSONL パス
SHADOW_LOG_PATH: str = os.getenv(
    "SHADOW_LOG_PATH",
    os.path.join(os.path.dirname(__file__), "eval", "traffic", "data", "shadow_log.jsonl")
)
