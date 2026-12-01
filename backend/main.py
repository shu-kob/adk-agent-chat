"""
FastAPI バックエンド API エントリーポイント (backend/main.py)

【役割】
- React フロントエンドからの REST API リクエストを受け付け、ルーティング・バリデーションを行う。
- Google ADK Agent (`agent_manager`) と連携してチャット応答を生成・返却する。
- セッションの初期化、破棄、ヘルスチェック、設定確認エンドポイントを提供する。
"""

import uuid
import random
import logging
from typing import Optional, Dict, Any
from fastapi import FastAPI, HTTPException, Response, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

# ロガー初期化
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("adk_main")

# 外部設定・エージェントマネージャーの参照
import config  # config.py から GEMINI_MODEL, GOOGLE_API_KEY, HOST, PORT, CLOUD_RUN_REGION, GCP_LOCATION 等を参照
from agent import agent_manager, last_call_telemetry_var  # agent.py から ChatAgentManager シングルトンと計測用 ContextVar を参照

# ==============================================================================
# FastAPI アプリケーション初期化
# ==============================================================================
app = FastAPI(
    title="ADK Agent Chat API",
    description="Google Agent Development Kit (ADK) および Gemini を利用したチャットボット用 FastAPI バックエンド",
    version="1.0.0"
)

# React フロントエンド (localhost:3000 等) からのアクセスを許可する CORS ミドルウェア設定
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==============================================================================
# リクエスト / レスポンス データモデル定義 (Pydantic)
# ==============================================================================
class ChatRequest(BaseModel):
    """
    チャット送信リクエストモデル
    - message: ユーザーからの入力テキスト (必須)
    - session_id: 会話履歴を保持・識別するセッションID (省略時は新規UUID発行)
    - user_id: ユーザー識別子 (デフォルト: 'default_user')
    - ab_test_mode: 'always' (常時A/Bテスト), 'auto' (時々A/Bテスト), 'off' (通常チャット)
    """
    message: str = Field(..., description="ユーザーからの入力プロンプト/メッセージ", json_schema_extra={"example": "こんにちは！何ができますか？"})
    session_id: Optional[str] = Field(default=None, description="会話メモリ用のユニークなセッションID")
    user_id: Optional[str] = Field(default="default_user", description="ユーザー識別子")
    ab_test_mode: Optional[str] = Field(default="auto", description="A/Bテストの表示モード ('always', 'auto', 'off')")
    compare_model: Optional[str] = Field(default="random", description="Side-by-Side 比較対象モデル ('gemini-3.5-flash-lite', 'gemini-3.5-flash', 'gemini-4-argon', 'random')")
    routing_mode: Optional[str] = Field(default="manual", description="ルーティングモード ('manual' または 'auto')")
    max_output_tokens: Optional[int] = Field(default=None, description="最大出力トークン数 (レイテンシ計測等の生成制御用・省略可)")
    temperature: Optional[float] = Field(default=None, description="生成温度パラメータ (レイテンシ計測等の生成制御用・省略可)")
    thinking_budget: Optional[int] = Field(default=None, description="思考トークン予算 (0で思考無効化・省略可)")

class ChatResponse(BaseModel):
    """
    チャット応答レスポンスモデル
    - reply: AI アシスタントからの返答テキスト
    - session_id: 使用されたセッションID
    - model: 応答生成に使用されたモデル名
    - ab_test: Side-by-Side 比較用データ (A/Bテスト発生時のみ付与)
    - routed_info: 動的ルーティング判定情報 (routing_mode='auto' 時)
    """
    reply: str
    session_id: str
    model: str
    ab_test: Optional[Dict[str, Any]] = None
    routed_info: Optional[Dict[str, Any]] = None

class FeedbackRequest(BaseModel):
    """
    Side-by-Side A/Bテスト ユーザー投票リクエストモデル
    """
    ab_test_id: str
    session_id: str
    selected_choice: str = Field(..., description="'A', 'B', または 'tie'")
    mapping: Dict[str, str] = Field(..., description="A/Bとモデルキーの対応辞書")
    user_comment: Optional[str] = None

class BatchSubmitRequest(BaseModel):
    """
    Gemini Batch API 実行投入リクエストモデル
    """
    limit: Optional[int] = Field(default=100, description="処理対象クエリ件数上限")
    model_id: Optional[str] = Field(default=None, description="バッチ実行対象のモデルID")

class ResetSessionRequest(BaseModel):
    """
    セッションリセット要求モデル
    - session_id: 破棄対象のセッションID
    - user_id: ユーザー識別子
    """
    session_id: str
    user_id: Optional[str] = Field(default="default_user")

class ResetSessionResponse(BaseModel):
    """
    セッションリセット応答モデル
    """
    status: str
    session_id: str

# ==============================================================================
# API エンドポイント定義
# ==============================================================================
@app.get("/api/health")
async def health_check():
    """
    システムの稼働状態、設定モデル、および Cloud Run / Vertex AI リージョン情報を返却するヘルスチェックエンドポイント
    """
    return {
        "status": "ok",
        "model": config.GEMINI_MODEL,
        "adk_agent": "initialized",
        "cloud_run_region": config.CLOUD_RUN_REGION,
        "vertex_location": config.GCP_LOCATION,
    }

@app.get("/api/config")
async def get_config():
    """
    フロントエンド向けの設定情報（標準モデル名、APIキー設定有無、比較可能モデルリスト）を返却するエンドポイント
    """
    has_api_key = bool(config.GOOGLE_API_KEY) or config.USE_VERTEXAI
    logger.info(
        f"[Config] model={config.GEMINI_MODEL}, vertex_ai={config.USE_VERTEXAI}, "
        f"project={config.GCP_PROJECT}, location={config.GCP_LOCATION}"
    )
    return {
        "model": config.GEMINI_MODEL,
        "has_api_key": has_api_key,
        "default_compare_model": getattr(config, "SHADOW_MODEL_ID", "gemini-4-argon"),
        "compare_models": [
            {"id": "random", "name": "🎲 ランダム比較モード"},
            {"id": "gemini-3.5-flash-lite", "name": "3.5-flash-lite"},
            {"id": "gemini-3.5-flash", "name": "3.5-flash"},
            {"id": "gemini-4-argon", "name": "4-argon"},
        ]
    }

import time
from eval.traffic.store import global_traffic_store
from eval.traffic.shadow import global_shadow_runner
from eval.traffic.diff_analyzer import compute_shadow_diff_metrics, generate_shadow_diff_report
from eval.traffic.batch import GeminiBatchManager

@app.post("/api/chat", response_model=ChatResponse)
async def chat_endpoint(request: ChatRequest, response: Response):
    """
    ユーザーからのメッセージを受け取り、Google ADK Agent 経由で応答を生成して返却するメインエンドポイント
    
    【処理の流れ】
    1. メッセージが空でないかバリデーション (空なら HTTP 400 を送出)
    2. session_id が指定されていない場合は新規 UUID を生成
    3. 直前までの会話コンテキスト履歴を取得
    4. agent_manager.generate_response を呼び出して AI 応答および純粋 Gemini 呼び出し時間 (server_gemini_ms) を取得
    5. 会話履歴の更新およびトラフィックログへの自動蓄積 (Phase 3)
    6. オンライン・シャドウテストの非同期キック
    7. サーバー側処理時間・リージョン情報のレスポンスヘッダを付与し ChatResponse 形式で返却
    """
    req_start_perf = time.perf_counter()

    if not request.message or not request.message.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message content cannot be empty."
        )

    session_id = request.session_id or str(uuid.uuid4())
    user_id = request.user_id or "default_user"
    clean_message = request.message.strip()

    # 1. 直前までの会話履歴コンテキストを取得
    context = agent_manager.get_conversation_context(session_id)

    # 2. 動的モデルルーティング判定 (routing_mode='auto' 時)
    routed_info = None
    target_model = config.GEMINI_MODEL
    if request.routing_mode == "auto":
        from eval.traffic.router import route_model_for_query
        routed_info = route_model_for_query(clean_message)
        target_model = routed_info["model_id"]

    logger.info(
        f"[Chat] session={session_id[:8]}... input='{clean_message[:40]}' "
        f"routing={request.routing_mode} target_model={target_model}"
    )

    # 3. 応答生成およびレイテンシ計測 (ContextVar を初期化してリクエスト単位の計測値を取得)
    last_call_telemetry_var.set(None)
    gen_kwargs: Dict[str, Any] = {
        "session_id": session_id,
        "prompt": clean_message,
        "user_id": user_id,
        "model_name": target_model,
    }
    if request.max_output_tokens is not None:
        gen_kwargs["max_output_tokens"] = request.max_output_tokens
    if request.temperature is not None:
        gen_kwargs["temperature"] = request.temperature
    if request.thinking_budget is not None:
        gen_kwargs["thinking_budget"] = request.thinking_budget

    gemini_start_perf = time.perf_counter()
    try:
        reply = await agent_manager.generate_response(**gen_kwargs)
    except Exception as e:
        logger.exception(f"[Chat ERROR] generate_response failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Agent error: {str(e)}"
        )
    fallback_gemini_ms = (time.perf_counter() - gemini_start_perf) * 1000.0

    telemetry = last_call_telemetry_var.get()
    if telemetry is not None:
        server_gemini_ms = float(telemetry["gemini_ms"])
        exec_path = str(telemetry["execution_path"])
        gemini_status = str(telemetry["gemini_status"])
    else:
        # 単体テストで generate_response がモック差し替えされた場合のフォールバック計測値
        server_gemini_ms = fallback_gemini_ms
        exec_path = agent_manager.last_execution_path or "mock"
        gemini_status = "ok"

    latency_ms = int(round(server_gemini_ms))
    logger.info(f"[Chat] reply generated in {latency_ms}ms (length={len(reply)}, path={exec_path})")

    # 4. 会話履歴へのターン追加
    agent_manager.append_conversation_turn(session_id, "user", clean_message)
    agent_manager.append_conversation_turn(session_id, "assistant", reply)

    # 4. 実トラフィックの自動蓄積 (Phase 3: 個人情報マスキング付き)
    provider_route = "vertex_ai" if config.USE_VERTEXAI else "ai_studio"
    instruction = (
        "You are a helpful, friendly, and highly intelligent AI assistant powered by "
        f"Google ADK and Gemini ({config.GEMINI_MODEL}). "
        "Respond concisely and accurately in markdown format when appropriate."
    )
    if config.TRAFFIC_CAPTURE_ENABLED:
        try:
            global_traffic_store.record_interaction(
                session_id=session_id,
                input_text=clean_message,
                conversation_context=context,
                output_text=reply,
                model_id=config.GEMINI_MODEL,
                provider_route=provider_route,
                instruction=instruction,
                generation_config={"temperature": request.temperature if request.temperature is not None else 0.0},
                latency_ms=latency_ms
            )
        except Exception:
            # ログ保存失敗がチャット応答自体をブロックしないよう例外ハンドリング
            pass

    # 5. A/B テスト (Side-by-Side) または非同期シャドウテストの実行
    ab_test_payload = None
    ab_mode = request.ab_test_mode or "auto"
    should_run_ab = False

    if global_shadow_runner.enabled:
        if ab_mode == "always":
            should_run_ab = True
        elif ab_mode == "auto":
            # 30% の確率で Side-by-Side A/B テストを発生させる
            should_run_ab = (random.random() < 0.3)
        elif ab_mode == "off":
            should_run_ab = False

    if should_run_ab:
        try:
            # 候補モデルを実行し、位置バイアス防止のため A/B をランダムシャッフル
            ab_test_payload = await global_shadow_runner.run_blind_ab_test(
                session_id=session_id,
                input_text=clean_message,
                conversation_context=context,
                production_output=reply,
                production_model_id=target_model,
                production_latency_ms=latency_ms,
                instruction=instruction,
                generation_config={"temperature": 0.0},
                candidate_model_id=request.compare_model
            )
        except Exception:
            pass
    else:
        # A/B テスト非対象時は完全非同期でシャドウテストを実行
        try:
            global_shadow_runner.schedule_shadow(
                session_id=session_id,
                input_text=clean_message,
                conversation_context=context,
                production_output=reply,
                production_model_id=target_model,
                production_latency_ms=latency_ms,
                instruction=instruction,
                generation_config={"temperature": 0.0},
                candidate_model_id=request.compare_model
            )
        except Exception:
            pass

    server_total_ms = max((time.perf_counter() - req_start_perf) * 1000.0, server_gemini_ms)

    # 6. リージョン別レイテンシ検証用の計測レスポンスヘッダ付与
    response.headers["X-Server-Gemini-Ms"] = f"{server_gemini_ms:.2f}"
    response.headers["X-Server-Total-Ms"] = f"{server_total_ms:.2f}"
    response.headers["X-CloudRun-Region"] = config.CLOUD_RUN_REGION
    response.headers["X-Vertex-Location"] = config.GCP_LOCATION
    response.headers["X-Execution-Path"] = exec_path
    response.headers["X-Gemini-Status"] = gemini_status

    return ChatResponse(
        reply=reply,
        session_id=session_id,
        model=target_model,
        ab_test=ab_test_payload,
        routed_info=routed_info
    )


@app.post("/api/eval/feedback")
async def submit_feedback_endpoint(feedback: FeedbackRequest):
    """
    Side-by-Side A/Bテストに対するユーザー投票を記録するエンドポイント
    """
    record = global_shadow_runner.record_feedback(
        ab_test_id=feedback.ab_test_id,
        session_id=feedback.session_id,
        selected_choice=feedback.selected_choice,
        mapping=feedback.mapping,
        user_comment=feedback.user_comment
    )
    return {"status": "ok", "feedback_id": record["feedback_id"]}


@app.get("/api/eval/feedback/summary")
async def get_feedback_summary_endpoint():
    """
    蓄積された Side-by-Side ユーザー投票（勝率サマリ）を返却するエンドポイント
    """
    return global_shadow_runner.get_feedback_summary()


@app.get("/api/eval/shadow/status")
async def get_shadow_status():
    """
    現在のシャドウテスト実行設定および稼働状態を返却するエンドポイント
    """
    return {
        "enabled": global_shadow_runner.enabled,
        "candidate_model_id": global_shadow_runner.candidate_model_id,
        "sample_rate": global_shadow_runner.sample_rate,
        "timeout_sec": global_shadow_runner.timeout_sec,
        "log_file_path": global_shadow_runner.log_file_path
    }


@app.get("/api/eval/shadow/report")
async def get_shadow_report(limit: Optional[int] = 100):
    """
    蓄積されたシャドウテストログの集計メトリクスおよび Markdown レポートを返却するエンドポイント
    """
    records = global_shadow_runner.load_shadow_records(limit=limit)
    metrics = compute_shadow_diff_metrics(records)
    report_md = generate_shadow_diff_report(metrics)
    return {
        "metrics": metrics,
        "report_markdown": report_md
    }


@app.get("/api/eval/batch/finops")
async def get_batch_finops_report(limit: Optional[int] = 100):
    """
    Gemini Batch API (50% OFF) 活用による FinOps コスト削減試算レポートを返却するエンドポイント
    """
    batch_mgr = GeminiBatchManager()
    report_md = batch_mgr.generate_finops_report(limit=limit)
    _, count = batch_mgr.prepare_batch_input_file(limit=limit)
    savings = batch_mgr.calculate_cost_savings(total_queries=count)
    return {
        "savings": savings,
        "report_markdown": report_md
    }


@app.post("/api/eval/batch/submit")
async def submit_batch_job_endpoint(request: BatchSubmitRequest):
    """
    蓄積トラフィックから Gemini Batch API 向けリクエストファイルを生成し、バッチ推論ジョブを実行するエンドポイント
    """
    batch_mgr = GeminiBatchManager(candidate_model_id=request.model_id)
    job_result = batch_mgr.submit_batch_job(limit=request.limit, model_id=request.model_id)
    return {
        "status": "ok",
        "job": job_result
    }

@app.post("/api/sessions/reset", response_model=ResetSessionResponse)
async def reset_session_endpoint(request: ResetSessionRequest):
    """
    指定されたセッションIDのメモリ（会話履歴）を破棄しリセットするエンドポイント
    """
    await agent_manager.clear_session(session_id=request.session_id, user_id=request.user_id or "default_user")
    return ResetSessionResponse(
        status="session_cleared",
        session_id=request.session_id
    )

# 開発サーバー直接起動用
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=config.HOST, port=config.PORT, reload=True)
