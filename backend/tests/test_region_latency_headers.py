"""
リージョン別レイテンシ計測用拡張の受け入れテスト (backend/tests/test_region_latency_headers.py)

【受け入れ条件 (Acceptance Criteria)】
- AC-1: POST /api/chat が既存のレスポンススキーマを維持したまま、サーバー処理時間およびリージョン情報のレスポンスヘッダ
        (X-Server-Gemini-Ms, X-Server-Total-Ms, X-CloudRun-Region, X-Vertex-Location, X-Execution-Path, X-Gemini-Status) を返すこと。
- AC-2: POST /api/chat でベンチマーク用の生成設定 (max_output_tokens, temperature, thinking_budget) を任意指定でき、
        agent_manager.generate_response へ引き渡されること。
- AC-3: ChatAgentManager が google-adk のイベント parts から思考パート (thought=True) を除いた可視テキストを抽出し、
        フォールバック用の genai.Client インスタンスをキャッシュ再利用すること。
- AC-4: GET /api/health で cloud_run_region / vertex_location を確認でき、Cloud Run デプロイ用の Dockerfile と .dockerignore が整備されていること。
"""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient

import config
from agent import ChatAgentManager
from main import app


def test_ac1_chat_response_includes_latency_and_region_headers(monkeypatch):
    """AC-1: /api/chat レスポンスヘッダに計測メトリクスとリージョン情報が付与され、既存JSON互換であること"""
    from agent import agent_manager
    from eval.traffic.shadow import global_shadow_runner

    async def fake_generate(*args, **kwargs):
        await asyncio.sleep(0.02)
        return "テスト応答です"

    monkeypatch.setattr(config, "CLOUD_RUN_REGION", "asia-northeast1")
    monkeypatch.setattr(config, "GCP_LOCATION", "asia-northeast1")
    monkeypatch.setattr(agent_manager, "generate_response", fake_generate)
    monkeypatch.setattr(global_shadow_runner, "schedule_shadow", MagicMock())

    client = TestClient(app)
    resp = client.post(
        "/api/chat",
        json={
            "message": "レイテンシ計測テスト",
            "session_id": "bench_sess_01",
            "ab_test_mode": "off",
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["reply"] == "テスト応答です"
    assert body["session_id"] == "bench_sess_01"

    # 必須レスポンスヘッダの検証
    assert "x-server-gemini-ms" in resp.headers
    assert "x-server-total-ms" in resp.headers
    assert resp.headers["x-cloudrun-region"] == "asia-northeast1"
    assert resp.headers["x-vertex-location"] == "asia-northeast1"
    assert "x-execution-path" in resp.headers
    assert "x-gemini-status" in resp.headers

    gemini_ms = float(resp.headers["x-server-gemini-ms"])
    total_ms = float(resp.headers["x-server-total-ms"])
    assert gemini_ms >= 10.0
    assert total_ms >= gemini_ms


def test_ac2_chat_request_forwards_generation_overrides(monkeypatch):
    """AC-2: max_output_tokens / temperature / thinking_budget が generate_response に渡されること"""
    from agent import agent_manager
    from eval.traffic.shadow import global_shadow_runner

    mock_gen = AsyncMock(return_value="OK")
    monkeypatch.setattr(agent_manager, "generate_response", mock_gen)
    monkeypatch.setattr(global_shadow_runner, "schedule_shadow", MagicMock())

    client = TestClient(app)
    resp = client.post(
        "/api/chat",
        json={
            "message": "OKとだけ返答してください。",
            "session_id": "bench_sess_02",
            "ab_test_mode": "off",
            "max_output_tokens": 32,
            "temperature": 0.0,
            "thinking_budget": 0,
        },
    )
    assert resp.status_code == 200
    call_kwargs = mock_gen.call_args.kwargs
    assert call_kwargs["max_output_tokens"] == 32
    assert call_kwargs["temperature"] == 0.0
    assert call_kwargs["thinking_budget"] == 0


def test_ac3_agent_extracts_non_thought_parts_and_caches_genai_client():
    """AC-3: ADK イベント parts から思考トークンを除外して抽出し、GenAI クライアントを再利用すること"""
    async def run():
        manager = ChatAgentManager(model_name="gemini-3.5-flash", allow_fallback=True)

        # 1. parts 抽出（thought=True を除外し可視テキストのみ連結）
        part_thought = MagicMock(text="内部思考プロセス", thought=True)
        part_visible = MagicMock(text="最終回答テキスト", thought=False)
        ev = MagicMock()
        ev.content = MagicMock(parts=[part_thought, part_visible])

        async def fake_stream(**kwargs):
            yield ev

        mock_runner = MagicMock()
        mock_runner.run_async = MagicMock(side_effect=fake_stream)
        manager.runner = mock_runner
        manager.session_service = MagicMock()
        manager.session_service.get_session = MagicMock(return_value=MagicMock())

        with patch("agent.ADK_AVAILABLE", True), patch("config.USE_VERTEXAI", True):
            reply = await manager.generate_response(session_id="s_parts", prompt="テスト")
            assert reply == "最終回答テキスト"
            assert manager.last_execution_path == "adk"

        # 2. フォールバック時の genai.Client キャッシュ再利用検証
        manager.runner = None
        with patch("agent.ADK_AVAILABLE", False), \
             patch("agent.GENAI_AVAILABLE", True), \
             patch("config.USE_VERTEXAI", True), \
             patch("config.GCP_PROJECT", "test-proj"), \
             patch("config.GCP_LOCATION", "asia-northeast1"), \
             patch("google.genai.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_resp = MagicMock(text="Cached SDK Reply")
            mock_client.models.generate_content.return_value = mock_resp
            mock_client_cls.return_value = mock_client

            r1 = await manager.generate_response(
                session_id="s_sdk",
                prompt="1回目",
                max_output_tokens=32,
                temperature=0.0,
                thinking_budget=0,
            )
            r2 = await manager.generate_response(
                session_id="s_sdk",
                prompt="2回目",
                max_output_tokens=32,
                temperature=0.0,
                thinking_budget=0,
            )
            assert r1 == "Cached SDK Reply"
            assert r2 == "Cached SDK Reply"
            # 同一プロジェクト・ロケーション設定では Client インスタンスが1回のみ生成され再利用されること
            assert mock_client_cls.call_count == 1

    asyncio.run(run())


def test_ac4_health_region_metadata_and_dockerfile_exists():
    """AC-4: /api/health のリージョン情報と Cloud Run 用 Dockerfile / .dockerignore の存在検証"""
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "cloud_run_region" in data
    assert "vertex_location" in data

    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dockerfile_path = os.path.join(backend_dir, "Dockerfile")
    dockerignore_path = os.path.join(backend_dir, ".dockerignore")

    assert os.path.isfile(dockerfile_path), "backend/Dockerfile が存在しません"
    assert os.path.isfile(dockerignore_path), "backend/.dockerignore が存在しません"

    with open(dockerfile_path, "r", encoding="utf-8") as f:
        dockerfile_content = f.read()
    assert "uvicorn" in dockerfile_content
    assert "PORT" in dockerfile_content

    with open(dockerignore_path, "r", encoding="utf-8") as f:
        dockerignore_content = f.read()
    assert ".env" in dockerignore_content
    assert ".venv" in dockerignore_content
