"""
Google Agent Development Kit (ADK) エージェント & セッションライフサイクル管理モジュール (backend/agent.py)

【役割】
- Google ADK の LlmAgent, Runner, InMemorySessionService をインスタンス化し、会話コンテキストをセッションID単位で管理する。
- 評価モード（allow_fallback=False）および本番チャットモード（allow_fallback=True: ADK失敗時にgoogle-genai直呼びへフォールバック）を制御する。
- 実行経路（'adk' または 'genai_sdk_fallback'）および Vertex AI / Gemini 純粋呼び出し時間（server_gemini_ms）をリクエスト単位で追跡・記録する。
"""

import asyncio
import contextvars
import logging
import time
from typing import Optional, List, Dict, Any, Tuple
import config  # config.py から GEMINI_MODEL, GOOGLE_API_KEY, USE_VERTEXAI, GCP_PROJECT, GCP_LOCATION 等を参照

logger = logging.getLogger("adk_agent")

# 非同期タスク（リクエスト）単位で直近の Gemini 呼び出しテレメトリを分離保持する ContextVar
last_call_telemetry_var: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "last_call_telemetry", default=None
)

# Google ADK パッケージのインポート試行
try:
    from google.adk.agents.llm_agent import LlmAgent
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types
    ADK_AVAILABLE = True
except ImportError:
    ADK_AVAILABLE = False
    types = None  # type: ignore
    logger.warning("google-adk パッケージが見つかりません。google-genai SDK 直接呼び出しへフォールバックします。")

# Google GenAI SDK パッケージのインポート試行
try:
    from google import genai
    if types is None:
        from google.genai import types  # type: ignore
    GENAI_AVAILABLE = True
except ImportError:
    GENAI_AVAILABLE = False
    logger.warning("google-genai パッケージが見つかりません。")


def _classify_error_status(error_str: str) -> str:
    """
    例外メッセージ文字列から HTTP / Vertex AI エラーステータス種別を分類するヘルパー関数。

    :param error_str: 例外の文字列表現
    :return: 分類ラベル ('rate_limited_429', 'failed_precondition_400', 'not_found_404', 'upstream_error')
    """
    upper = error_str.upper()
    if "429" in upper or "RESOURCE_EXHAUSTED" in upper:
        return "rate_limited_429"
    if "FAILED_PRECONDITION" in upper or "400" in upper:
        return "failed_precondition_400"
    if "NOT_FOUND" in upper or "404" in upper:
        return "not_found_404"
    return "upstream_error"


def _extract_event_text(event: Any) -> str:
    """
    Google ADK Runner が生成する Event オブジェクト（またはテスト用モックイベント）から、
    内部思考トークン（thought=True）を除いた可視テキスト応答のみを抽出するヘルパー関数。

    :param event: ADK Event インスタンスまたはモックオブジェクト
    :return: 抽出されたテキスト文字列（該当なしの場合は空文字列）
    """
    content = getattr(event, "content", None)
    if content is not None:
        # 1. 実 ADK Event: content.parts リストから可視テキストパートのみを連結
        parts = getattr(content, "parts", None)
        if isinstance(parts, (list, tuple)):
            extracted: List[str] = []
            for part in parts:
                if getattr(part, "thought", False):
                    continue
                part_text = getattr(part, "text", None)
                if isinstance(part_text, str):
                    extracted.append(part_text)
            return "".join(extracted)
        # 2. 単体テスト用モック互換: content が直接 str の場合
        if isinstance(content, str):
            return content

    # 3. 後方互換フォールバック: event.text が str の場合
    ev_text = getattr(event, "text", None)
    if isinstance(ev_text, str):
        return ev_text
    return ""


def _build_generate_content_config(
    max_output_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    thinking_budget: Optional[int] = None,
) -> Any:
    """
    ベンチマーク制御パラメータから google.genai.types.GenerateContentConfig を構築する。
    すべての引数が None の場合は既存挙動を維持するため None を返却する。

    :param max_output_tokens: 最大出力トークン数（任意）
    :param temperature: 生成温度（任意）
    :param thinking_budget: 思考トークン予算（0 指定時は思考を無効化、任意）
    :return: GenerateContentConfig インスタンス、または未指定時は None
    """
    if max_output_tokens is None and temperature is None and thinking_budget is None:
        return None
    if types is None:
        return None

    cfg_kwargs: Dict[str, Any] = {}
    if max_output_tokens is not None:
        cfg_kwargs["max_output_tokens"] = max_output_tokens
    if temperature is not None:
        cfg_kwargs["temperature"] = temperature
    if thinking_budget is not None and hasattr(types, "ThinkingConfig"):
        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=thinking_budget)
    return types.GenerateContentConfig(**cfg_kwargs)


class ChatAgentManager:
    """
    Google ADK Agent のインスタンス、ランナー、クライアント接続プール、およびセッションのライフサイクルを統合管理するクラス
    """

    def __init__(self, model_name: str = config.GEMINI_MODEL, allow_fallback: bool = True):
        """
        初期化メソッド

        :param model_name: 使用する Gemini モデル名 (デフォルト: config.GEMINI_MODEL)
        :param allow_fallback: ADK 実行失敗時に GenAI SDK 直呼びへフォールバックすることを許可するかどうか。
                               評価実行時は測定の厳密性を確保するため False を指定する。
        """
        self.model_name = model_name
        self.allow_fallback = allow_fallback
        self.last_execution_path: Optional[str] = None  # 直近の実行経路 ('adk' または 'genai_sdk_fallback')
        self.last_gemini_ms: float = 0.0  # 直近の Gemini 呼び出し所要時間 (ms)
        self.last_gemini_status: str = "ok"  # 直近の Gemini ステータス分類
        self.history: Dict[str, List[Dict[str, str]]] = {}  # セッションごとの会話コンテキスト履歴
        self.session_service = None
        self.runner = None
        self.adk_agent = None
        # 生成設定・モデル別の ADK Runner キャッシュ（HTTP/TLS コネクション再利用のため保持）
        self._runner_cache: Dict[Tuple[Any, ...], Any] = {}
        # フォールバック用の genai.Client キャッシュ（リクエスト毎の TCP/TLS 再ハンドシェイクを防止）
        self._genai_clients: Dict[Tuple[Any, ...], Any] = {}
        self._init_adk()

    def _build_instruction(self, model_name: str) -> str:
        """
        指定モデル名に応じた標準システムインストラクション文字列を生成する。

        :param model_name: モデル識別子
        :return: システムインストラクション文字列
        """
        return (
            "You are a helpful, friendly, and highly intelligent AI assistant powered by "
            f"Google ADK and Gemini ({model_name}). "
            "Respond concisely and accurately in markdown format when appropriate."
        )

    def _init_adk(self):
        """
        Google ADK の LlmAgent, InMemorySessionService, Runner を初期化する内部メソッド
        """
        if ADK_AVAILABLE:
            try:
                # 1. システムインストラクションを付与した LlmAgent の作成
                self.adk_agent = LlmAgent(
                    name="chat_assistant",
                    model=self.model_name,
                    instruction=self._build_instruction(self.model_name),
                )
                # 2. セッション管理サービスの作成
                self.session_service = InMemorySessionService()
                # 3. エージェントを実行する Runner の作成
                self.runner = Runner(
                    agent=self.adk_agent,
                    app_name="adk_chat_app",
                    session_service=self.session_service,
                )
                logger.info(f"ADK Agent の初期化に成功しました (モデル: {self.model_name})")
            except Exception as e:
                logger.error(f"ADK Agent の初期化に失敗しました: {e}")

    def _get_target_runner(
        self,
        active_model: str,
        max_output_tokens: Optional[int],
        temperature: Optional[float],
        thinking_budget: Optional[int],
    ) -> Any:
        """
        モデル名および生成パラメータに対応する ADK Runner を取得（またはキャッシュ生成）する。
        単体テストで self.runner がモックに差し替えられている場合はそのまま self.runner を返却する。

        :param active_model: 実行対象モデル名
        :param max_output_tokens: 最大出力トークン数（任意）
        :param temperature: 生成温度（任意）
        :param thinking_budget: 思考トークン予算（任意）
        :return: ADK Runner インスタンス（またはテストモック）
        """
        if self.runner is None:
            return None
        # 単体テストで MagicMock 等に差し替えられている場合は最優先でそのまま利用
        if not (ADK_AVAILABLE and isinstance(self.runner, Runner)):
            return self.runner
        # デフォルト設定かつデフォルトモデルの場合は初期 Runner をそのまま返却
        if (
            active_model == self.model_name
            and max_output_tokens is None
            and temperature is None
            and thinking_budget is None
        ):
            return self.runner

        cache_key = (active_model, max_output_tokens, temperature, thinking_budget)
        if cache_key not in self._runner_cache:
            gen_cfg = _build_generate_content_config(
                max_output_tokens=max_output_tokens,
                temperature=temperature,
                thinking_budget=thinking_budget,
            )
            agent_kwargs: Dict[str, Any] = {
                "name": "chat_assistant",
                "model": active_model,
                "instruction": self._build_instruction(active_model),
            }
            if gen_cfg is not None:
                agent_kwargs["generate_content_config"] = gen_cfg
            custom_agent = LlmAgent(**agent_kwargs)
            self._runner_cache[cache_key] = Runner(
                agent=custom_agent,
                app_name="adk_chat_app",
                session_service=self.session_service,
            )
        return self._runner_cache[cache_key]

    def _get_genai_client(self) -> Any:
        """
        接続設定（Vertex AI / AI Studio）に対応する google.genai.Client をキャッシュから取得または新規作成する。
        同一プロセス内で HTTP コネクションプール (Keep-Alive) を再利用し、余分な TLS ハンドシェイク遅延を防ぐ。

        :return: google.genai.Client インスタンス
        """
        if config.USE_VERTEXAI:
            key = ("vertexai", config.GCP_PROJECT, config.GCP_LOCATION)
            if key not in self._genai_clients:
                self._genai_clients[key] = genai.Client(
                    vertexai=True,
                    project=config.GCP_PROJECT,
                    location=config.GCP_LOCATION,
                )
            return self._genai_clients[key]
        else:
            key = ("aistudio", config.GOOGLE_API_KEY)
            if key not in self._genai_clients:
                self._genai_clients[key] = genai.Client(api_key=config.GOOGLE_API_KEY)
            return self._genai_clients[key]

    def _record_telemetry(self, gemini_ms: float, execution_path: str, gemini_status: str) -> None:
        """
        リクエスト単位の ContextVar およびインスタンス属性に計測テレメトリを記録する。

        :param gemini_ms: Gemini API 呼び出し所要時間 (ミリ秒)
        :param execution_path: 実行経路識別子 ('adk', 'genai_sdk_fallback', 'none')
        :param gemini_status: ステータス分類 ('ok', 'rate_limited_429', 'failed_precondition_400', 等)
        """
        self.last_gemini_ms = gemini_ms
        self.last_execution_path = execution_path if execution_path != "none" else None
        self.last_gemini_status = gemini_status
        last_call_telemetry_var.set(
            {
                "gemini_ms": gemini_ms,
                "execution_path": execution_path,
                "gemini_status": gemini_status,
            }
        )

    async def get_or_create_session(self, session_id: str, user_id: str = "default_user"):
        """
        指定されたセッションIDに対応するセッションオブジェクトを取得、存在しなければ新規作成する。

        :param session_id: セッションの一意識別子
        :param user_id: ユーザー識別子
        :return: Session オブジェクト (取得不可の場合は None)
        """
        if ADK_AVAILABLE and self.session_service:
            try:
                res = self.session_service.get_session(
                    app_name="adk_chat_app",
                    user_id=user_id,
                    session_id=session_id,
                )
                session = await res if asyncio.iscoroutine(res) else res

                if not session:
                    res_create = self.session_service.create_session(
                        app_name="adk_chat_app",
                        user_id=user_id,
                        session_id=session_id,
                    )
                    session = await res_create if asyncio.iscoroutine(res_create) else res_create
                return session
            except Exception as e:
                logger.error(f"セッション {session_id} の取得/作成中にエラーが発生しました: {e}")
        return None

    async def generate_response(
        self,
        session_id: str,
        prompt: str,
        user_id: str = "default_user",
        model_name: Optional[str] = None,
        max_output_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        thinking_budget: Optional[int] = None,
    ) -> str:
        """
        ユーザープロンプトを処理し、AI からのテキスト応答を生成して返却する。

        :param session_id: 会話履歴を保持するセッションID
        :param prompt: ユーザー入力テキスト
        :param user_id: ユーザー識別子
        :param model_name: 指定モデル名（省略時は self.model_name）
        :param max_output_tokens: 最大出力トークン数（ベンチマーク制御用・省略可）
        :param temperature: 生成温度（ベンチマーク制御用・省略可）
        :param thinking_budget: 思考トークン予算（ベンチマーク制御用・0で思考無効化・省略可）
        :return: 生成された応答文字列
        :raises RuntimeError: allow_fallback=False かつ ADK 実行失敗時に例外を送出
        """
        self.last_execution_path = None
        active_model = model_name or self.model_name

        # 認証情報の事前検証
        if not config.USE_VERTEXAI and not config.GOOGLE_API_KEY:
            self._record_telemetry(0.0, "none", "auth_missing")
            return (
                "⚠️ Authentication missing. Please set `GOOGLE_API_KEY` for AI Studio, "
                "or set `GOOGLE_GENAI_USE_VERTEXAI=true` and run `gcloud auth application-default login`."
            )

        # 1. Google ADK Runner 経由でのエージェント非同期実行を優先試行 (run_async)
        target_runner = self._get_target_runner(
            active_model=active_model,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            thinking_budget=thinking_budget,
        )
        if ADK_AVAILABLE and target_runner:
            t0 = time.perf_counter()
            try:
                await self.get_or_create_session(session_id=session_id, user_id=user_id)
                response_text = ""

                # 実 ADK Runner の場合は types.Content オブジェクトに変換、テストモック時は既存互換のため str を渡す
                if isinstance(target_runner, Runner) and types is not None:
                    adk_message: Any = types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=prompt)],
                    )
                else:
                    adk_message = prompt

                # Pure LLM 呼び出し時間を正確に測るためセッション取得後にタイマーを再設定
                t0 = time.perf_counter()

                if hasattr(target_runner, "run_async"):
                    events = target_runner.run_async(
                        user_id=user_id,
                        session_id=session_id,
                        new_message=adk_message,
                    )
                else:
                    events = target_runner.run(
                        user_id=user_id,
                        session_id=session_id,
                        new_message=adk_message,
                    )

                events = await events if asyncio.iscoroutine(events) else events

                if isinstance(events, str):
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    self._record_telemetry(elapsed_ms, "adk", "ok")
                    return events

                # 非同期イテレータ (AsyncGenerator) から可視テキストを抽出
                if hasattr(events, "__aiter__"):
                    async for event in events:
                        response_text += _extract_event_text(event)
                elif hasattr(events, "__iter__"):
                    for event in events:
                        response_text += _extract_event_text(event)

                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if response_text:
                    self._record_telemetry(elapsed_ms, "adk", "ok")
                    return response_text
            except Exception as e:
                if not self.allow_fallback:
                    logger.error(f"ADK runner error (フォールバック無効モード): {e}")
                    raise
                logger.warning(f"ADK runner 実行エラー: {e}。GenAI SDK 直接呼び出しへフォールバックします。")

        # フォールバック無効モードで ADK が失敗した場合は例外を送出
        if ADK_AVAILABLE and not self.allow_fallback:
            raise RuntimeError("ADK runner could not process request and fallback is disabled.")

        # 2. google-genai SDK 直接呼び出しへのフォールバック (キャッシュ済み Client + asyncio.to_thread)
        if GENAI_AVAILABLE:
            t0 = time.perf_counter()
            try:
                client = self._get_genai_client()
                gen_cfg = _build_generate_content_config(
                    max_output_tokens=max_output_tokens,
                    temperature=temperature,
                    thinking_budget=thinking_budget,
                )
                call_kwargs: Dict[str, Any] = {
                    "model": active_model,
                    "contents": prompt,
                }
                if gen_cfg is not None:
                    call_kwargs["config"] = gen_cfg

                # 同期 API 呼び出しをスレッドプールへ委譲し、FastAPI イベントループのブロックを防止
                t0 = time.perf_counter()
                response = await asyncio.to_thread(
                    client.models.generate_content,
                    **call_kwargs,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self._record_telemetry(elapsed_ms, "genai_sdk_fallback", "ok")
                return response.text if response.text else "No response generated."
            except Exception as e:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                err_str = str(e)
                self._record_telemetry(elapsed_ms, "genai_sdk_fallback", _classify_error_status(err_str))
                logger.error(f"GenAI SDK 実行エラー: {e}")
                if not self.allow_fallback:
                    raise
                return f"Error communicating with Gemini ({active_model}): {err_str}"

        if not self.allow_fallback:
            raise RuntimeError("Neither google-adk nor google-genai could process the request.")

        self._record_telemetry(0.0, "none", "unavailable")
        return "Error: Neither google-adk nor google-genai could process the request."

    def get_conversation_context(self, session_id: str) -> List[Dict[str, str]]:
        """
        指定されたセッションIDの直前までの会話コンテキスト履歴を取得する。

        :param session_id: セッションID
        :return: [{"role": "user"|"assistant", "text": "..."}] のリスト
        """
        return list(self.history.get(session_id, []))

    def append_conversation_turn(self, session_id: str, role: str, text: str):
        """
        セッション履歴に会話ターンを追加する。

        :param session_id: セッションID
        :param role: 'user' または 'assistant'
        :param text: 発言内容
        """
        self.history.setdefault(session_id, []).append({"role": role, "text": text})

    async def clear_session(self, session_id: str, user_id: str = "default_user") -> bool:
        """
        指定されたセッションIDの会話履歴メモリを破棄する。

        :param session_id: 破棄対象のセッションID
        :param user_id: ユーザー識別子
        :return: 破棄成功フラグ (bool)
        """
        self.history.pop(session_id, None)
        if ADK_AVAILABLE and self.session_service:
            try:
                res = self.session_service.delete_session(
                    app_name="adk_chat_app",
                    user_id=user_id,
                    session_id=session_id,
                )
                if asyncio.iscoroutine(res):
                    await res
                return True
            except Exception as e:
                logger.error(f"セッション {session_id} の削除中にエラーが発生しました: {e}")
        return True


# シングルトンインスタンスの生成 (FastAPI 等から共有参照)
agent_manager = ChatAgentManager()
