# 📘 ADK Agent Chat システム全体詳細仕様書 (SPECIFICATION)

> **⚠️ 仕様書保守・開発ルール**:
> 1. **ATDD (Acceptance Test-Driven Development) / TDD の徹底**:
>    - PBI（ユーザーストーリー・タスク）から受け入れ条件 (Acceptance Criteria) を抽出。
>    - **受け入れ条件が曖昧な場合は推測せず必ず人間（ユーザー）に確認すること**。
>    - 受け入れ条件をテストケースとして先に作成し、**必ず Red → Green → Refactor** のサイクルで実装・検証すること。
> 2. **日本語コメント & Docstring の徹底**:
>    - 関数・クラス・メソッドには引数（型・意味）、戻り値（型・意味）、例外を明記した丁寧な日本語 Docstring を付与すること。
>    - 複雑なロジックには「何のために何をしているか」のステップ解説をこまめに記述すること。
>    - グローバル変数や外部モジュール参照の用途・役割を明記すること。
>    - コード変更時は必ずコメントも整合性を保って同期更新すること。
> 3. **仕様書の同期更新**: 本リポジトリ内のソースコード（フロントエンド・バックエンド・評価基盤）に変更・機能追加・仕様変更を加えた場合は、**必ず本仕様書 (`docs/SPECIFICATION.md`) も同期して更新すること**。
> 4. 追補仕様書一覧:
>    - [追補仕様 v1 (docs/SPECIFICATION_ADDENDUM_v1.md)](file:///Users/kobuchishu/programing/adk-agent-chat/docs/SPECIFICATION_ADDENDUM_v1.md): 測定信頼性確保・データセット拡充・トラフィックリプレイ設計
>    - [追補仕様 v2 (docs/SPECIFICATION_ADDENDUM_v2.md)](file:///Users/kobuchishu/programing/adk-agent-chat/docs/SPECIFICATION_ADDENDUM_v2.md): 仕様書整合性修正と構成整理規約
>    - [追補仕様 v3 (docs/SPECIFICATION_ADDENDUM_v3.md)](file:///Users/kobuchishu/programing/adk-agent-chat/docs/SPECIFICATION_ADDENDUM_v3.md): 実装確認事項 (ADK Runner非同期実行 & 差分指標設計意図)
>    - [追補仕様 v4 (docs/SPECIFICATION_ADDENDUM_v4.md)](file:///Users/kobuchishu/programing/adk-agent-chat/docs/SPECIFICATION_ADDENDUM_v4.md): 測定カバレッジとレート制限対応 (リトライ・スロットリング・共通マトリクス・失敗分布)

---

## 1. システム全体概要

`ADK Agent Chat` は、Google Agent Development Kit (ADK) および Google GenAI SDK を活用した、モダンなフルスタック AI チャットボットアプリケーションです。リアルタイム対話チャット機能に加え、複数世代の LLM モデルを決定論的ルールで客観評価するベンチマーク評価基盤および実トラフィックのリプレイ評価基盤を備えています。

```mermaid
graph TD
    User([ユーザー]) <--> Frontend[React + Vite Frontend<br/>:3000]
    Frontend <-->|REST API / CORS| Backend[FastAPI Backend<br/>:8000]
    
    subgraph Backend Core
        Backend <--> AgentManager[ChatAgentManager]
        AgentManager <--> ADK[Google ADK Runner<br/>& InMemorySessionService]
        AgentManager -.->|Fallback| GenAISDK[Google GenAI SDK]
    end

    subgraph LLM Providers
        ADK <-->|Vertex AI or AI Studio| Gemini[Gemini 系列<br/>標準: gemini-3.8-flash]
    end
    
    subgraph Evaluation["LLM Evaluation Benchmark (Phase 1 & 2)"]
        Dataset[(Benchmark Dataset<br/>30+ Cases, JSON Externalized)]
        Runner[eval/runner.py<br/>Multi-trial, temp=0.0]
        Evaluator[eval/evaluator.py<br/>Deterministic Assertions]
        Guard[eval/guard.py<br/>MergeGuard & Version Track]
        Aggregator[eval/aggregator.py<br/>Median & Failure Breakdown]
        Runner -->|Load| Dataset
        Runner -->|Ping Check| Gemini
        Runner -->|Eval Assertions| Evaluator
        Runner -->|Validate| Guard
        Runner -->|Aggregate| Aggregator
    end

    subgraph TrafficReplay["Traffic Capture & Replay (Phase 3)"]
        TrafficStore[eval/traffic/store.py<br/>PII Masking Hook]
        ReplayJob[eval/traffic/replay.py<br/>N Candidates Batch Replay]
        DiffAnalyzer[eval/traffic/diff_analyzer.py<br/>Deterministic Diff]
        Backend -->|Capture /api/chat| TrafficStore
        TrafficStore -->|Extract Queries| ReplayJob
        ReplayJob -->|Replay Outputs| DiffAnalyzer
    end
```

---

## 2. システム構成 & 技術スタック

### 2.1 技術スタック

| レイヤー | 技術 / ライブラリ | バージョン / 詳細 |
| :--- | :--- | :--- |
| **Frontend** | React, TypeScript, Vite | React 18, StrictMode |
| **Frontend Styling** | Vanilla CSS (CSS Variables) | Modern Dark Mode, Glassmorphism, Responsive |
| **Frontend Testing** | Vitest, React Testing Library | コンポーネント単体テスト |
| **Backend** | Python, FastAPI, Uvicorn | Python 3.11+, 非同期 REST API (async/await) |
| **Agent Framework** | Google Agent Development Kit (`google-adk`) | `LlmAgent`, `Runner`, `InMemorySessionService` (Fallback 対応) |
| **LLM SDK** | Google GenAI SDK (`google-genai`) | AI Studio (API Key) & Vertex AI (ADC) 両対応 |
| **LLM Models** | Gemini 系列 | 標準: `gemini-3.8-flash`。比較対象: `gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-4-argon`, `random` |
| **Evaluation** | Python 決定論的ルールベース評価エンジン | 決定論的アサーション (Regex, JSON Schema, 編集距離) |

---

## 3. バックエンド仕様 (`backend/`)

### 3.1 ディレクトリ構成
```text
backend/
├── agent.py            # ADK Agent / Runner / Session 管理
├── config.py           # 環境変数読み込み・モデル設定
├── main.py             # FastAPI ルーティング・API エンドポイント
├── Dockerfile          # Cloud Run デプロイ用コンテナ定義 (python:3.11-slim + uvicorn)
├── .dockerignore       # コンテナビルド除外定義 (.env, .venv, tests 等)
├── requirements.txt    # バックエンド依存パッケージ
├── .env                # 環境設定ファイル (Git 管理外)
├── .env.example        # 環境変数テンプレート
├── tests/              # バックエンド単体テスト
└── eval/               # LLM 評価基盤
    ├── dataset.py      # データセットローダー（定義本体は datasets/ 配下）
    ├── datasets/       # 評価データセット定義（外部化）
    │   └── benchmark_v2.json
    ├── evaluator.py    # 決定論的採点ロジック（アサーション単位）
    ├── precheck.py     # モデル事前疎通チェック
    ├── runner.py       # ベンチマーク実行
    ├── guard.py        # 集計時マージガード
    ├── aggregator.py   # 集計・レポート生成
    ├── results/        # 評価結果 (JSON / Markdown)
    └── traffic/        # 実トラフィック蓄積・リプレイ (Phase 3)
        ├── __init__.py
        ├── store.py            # トラフィック蓄積 & PII マスキング
        ├── replay.py           # N 候補バッチリプレイ実行ジョブ
        ├── shadow.py           # オンライン・シャドウテスト & Side-by-Side ブラインド A/B テスト
        ├── diff_analyzer.py    # 決定論的差分分析
        └── data/               # 蓄積データ (Git 管理外)
```

### 3.2 環境変数仕様 (`backend/config.py`)

| 環境変数名 | 必須 | デフォルト値 | 説明 |
| :--- | :---: | :--- | :--- |
| `GOOGLE_API_KEY` | △ | なし | Google AI Studio の API キー (AI Studio 経由時に必須) |
| `GOOGLE_GENAI_USE_VERTEXAI` | △ | `false` | `true` の場合、Vertex AI 経由で呼び出し (ADC 認証) |
| `GOOGLE_CLOUD_PROJECT` | △ | なし | Vertex AI 使用時の GCP プロジェクト ID |
| `GOOGLE_CLOUD_LOCATION` | - | `global` | Vertex AI のリージョン (例: `global`, `us-central1`, `asia-northeast1`) |
| `CLOUD_RUN_REGION` | - | `local` | レスポンスヘッダ `X-CloudRun-Region` 等で返却するデプロイリージョン識別子 |
| `TRAFFIC_CAPTURE_ENABLED` | - | `true` | `/api/chat` におけるトラフィックログファイル蓄積の有効フラグ (ベンチマーク時は `false` 指定可) |
| `GEMINI_MODEL` | - | `gemini-3.8-flash` | チャット機能で使用する標準ベースラインモデル |
| `SHADOW_TEST_ENABLED` | - | `false` | オンライン・シャドウテストおよび Side-by-Side 比較機能の有効フラグ |
| `SHADOW_MODEL_ID` | - | `gemini-3.8-flash` | 既定のシャドウ評価候補モデル |
| `HOST` | - | `0.0.0.0` | API サーバー待受ホスト |
| `PORT` | - | `8000` | API サーバー待受ポート |

### 3.3 REST API エンドポイント仕様 (`backend/main.py`)

#### ① `GET /api/health`
システムヘルスチェック、設定モデル状態、およびデプロイリージョン・Vertex AI ロケーション情報を取得。
- **Response (200 OK)**:
  ```json
  {
    "status": "ok",
    "model": "gemini-3.8-flash",
    "adk_agent": "initialized",
    "cloud_run_region": "local",
    "vertex_location": "global"
  }
  ```

#### ② `GET /api/config`
フロントエンド向けのモデル・APIキー設定状態および選択可能な比較対象モデル一覧の取得。`default_compare_model` には `config.SHADOW_MODEL_ID`（未設定時は `"gemini-4-argon"`）が返却される。
- **Response (200 OK)**:
  ```json
  {
    "model": "gemini-3.8-flash",
    "has_api_key": true,
    "default_compare_model": "gemini-4-argon",
    "compare_models": [
      { "id": "random", "name": "🎲 ランダム比較モード" },
      { "id": "gemini-3.5-flash-lite", "name": "3.5-flash-lite" },
      { "id": "gemini-3.5-flash", "name": "3.5-flash" },
      { "id": "gemini-4-argon", "name": "4-argon" }
    ]
  }
  ```

#### ③ `POST /api/chat`
ユーザーメッセージを受け取り、ADK Agent / Gemini からの応答を返却。Side-by-Side 比較時は指定された比較対象モデルとのブラインド A/B テストデータを同時に生成。
- **Request Body**:
  ```json
  {
    "message": "こんにちは！何ができますか？",
    "session_id": "optional-uuid-string",
    "user_id": "default_user",
    "ab_test_mode": "auto",
    "compare_model": "random",
    "routing_mode": "manual",
    "max_output_tokens": 512,
    "temperature": 0.0,
    "thinking_budget": 0
  }
  ```
  （※ `max_output_tokens`, `temperature`, `thinking_budget` はすべて任意指定パラメータ。省略時はモデルの標準挙動を維持）
- **Response Headers (リージョン別レイテンシ計測メタデータ)**:
  - `X-Server-Gemini-Ms`: Cloud Run サーバー内部で Vertex AI / Gemini 呼び出しに要した純粋時間 (ms)
  - `X-Server-Total-Ms`: `/api/chat` ハンドラ全体のサーバー側処理時間 (ms)
  - `X-CloudRun-Region`: `CLOUD_RUN_REGION` 設定値 (例: `asia-northeast1`, `asia-northeast2`, `local`)
  - `X-Vertex-Location`: `GOOGLE_CLOUD_LOCATION` 設定値 (例: `asia-northeast1`, `global`)
  - `X-Execution-Path`: 実行経路 (`adk` または `genai_sdk_fallback`)
  - `X-Gemini-Status`: 上流呼び出しステータス (`ok`, `rate_limited_429`, `failed_precondition_400` 等)
- **Response (200 OK)**:
  ```json
  {
    "reply": "こんにちは！私は Google ADK と Gemini で動く AI アシスタントです...",
    "session_id": "550e8400-e29b-41d4-a716-446655440000",
    "model": "gemini-3.8-flash",
    "ab_test": {
      "ab_test_id": "uuid-ab-test",
      "session_id": "550e8400-e29b-41d4-a716-446655440000",
      "choice_a": "回答Aの本文",
      "choice_b": "回答Bの本文",
      "reveal_info": { "A": "gemini-3.8-flash", "B": "gemini-4-argon" },
      "mapping": { "A": "production", "B": "candidate" }
    }
  }
  ```
- **Error Responses**:
  - `400 Bad Request`: メッセージが空または空白のみの場合。

#### ④ `POST /api/sessions/reset`
指定されたセッション ID の会話履歴メモリをクリア。
- **Request Body**:
  ```json
  {
    "session_id": "550e8400-e29b-41d4-a716-446655440000",
    "user_id": "default_user"
  }
  ```
- **Response (200 OK)**:
  ```json
  {
    "status": "session_cleared",
    "session_id": "550e8400-e29b-41d4-a716-446655440000"
  }
  ```

### 3.4 Agent 実行 & セッション制御アーキテクチャ (`backend/agent.py`)
- **`ChatAgentManager` クラス**:
  - `LlmAgent` をインスタンス化し、システムインストラクションを付与。
  - `InMemorySessionService` によりセッション ID ごとに会話コンテキストを永続化・分離。
  - `Runner.run_async` でエージェントを完全非同期実行し、イベントストリーム (`AsyncGenerator[Event, None]`) から最終テキスト応答をノンブロッキングに抽出。
  - ADK パッケージが利用できない環境またはエラー時は、`google-genai` クライアント経由で `models.generate_content` を `asyncio.to_thread` 経由でスレッド委譲して呼び出す安全な二重フォールバック構造を実装（評価実行時は `allow_fallback=False` で無効化）。FastAPI のイベントループを占有せず、複数ユーザーの並行リクエストを高速処理可能。

---

## 4. フロントエンド仕様 (`frontend/`)

### 4.1 コンポーネント構造
```text
frontend/src/
├── App.tsx             # メインアプリケーション・状態管理・API 通信
├── main.tsx            # React エントリーポイント
├── index.css           # グローバルスタイル (Design System, Variables)
├── types.ts            # 共通型定義 (Message, Config, ChatState)
└── components/
    ├── Header.tsx               # ヘッダー (タイトル、A/Bテスト・比較対象・ルーティング切替、標準モデルバージョンバッジ常時表示、バッチFinOps起動、セッションリセットボタン)
    ├── ChatMessage.tsx          # メッセージ表示 (ユーザー/アシスタント吹き出し、動的ルーティングバッジ、ローディングアニメーション)
    ├── SideBySideComparison.tsx # Side-by-Side ブラインド A/B テスト比較カード・投票 UI
    ├── BatchFinOpsModal.tsx     # Gemini Batch API (50% OFF) FinOps 試算・バッチジョブ投入モーダル
    └── ChatInput.tsx            # 入力フォーム (自動フォーカス、Enter 送信、Shift+Enter 改行)
```

### 4.2 状態管理とユーザー体験 (UX)
- **標準 Gemini バージョンの常時表示**: 上部メニューバー（`Header.tsx`）のモデルバッジ（`.badge-model`）には、ルーティングモード（自動 `auto` / 手動 `manual`）に関わらず、現在の標準ベースライン Gemini バージョン（例: `標準: gemini-3.8-flash`）を常時表示。
- **セッション永続化**: `sessionStorage` に `adk_chat_session_id` を保持し、同一タブ内でのリロード後も会話継続可能。
- **リセット機能**: 「会話をリセット」ボタンでバックエンドのセッションを破棄し、新しい `session_id` を自動発行。
- **自動スクロール**: 新規メッセージ受信時や応答生成時に最新メッセージへスムーズスクロール。
- **自動設定取得**: アプリ起動時に `/api/config` を呼び出し、現在の標準モデル名（`model`）やデフォルト比較対象モデル（`default_compare_model`）を自動反映。

---

## 5. LLM ベンチマーク評価基盤仕様 (`backend/eval/`)

### 5.1 測定の信頼性確保 & 評価設計原則 (Golden Dataset 系統)
評価は主観や LLM-as-a-judge によるブレを排除し、**100% 決定論的（Deterministic / Assertion-based）**なルールで採点します。

1. **評価対象ターゲットモデル (`eval/runner.py`)**: 以下の 3 モデルを比較対象として確定とする。
   - `gemini-3.7-flash`
   - `gemini-3.5-flash-lite`
   - `gemini-3.1-pro-preview`
2. **データセットの外部化 (`eval/datasets/benchmark_v2.json`)**: コード内リテラルから分離し、バージョン管理 (`v2.0.0`)。
3. **3カテゴリ各10ケース（計30ケース）への集中**: `structured_output`, `negative_constraint`, `multi_step_reasoning` の3カテゴリ各10件を有効化し、難易度（`basic`, `intermediate`, `advanced`）を設定。他カテゴリは `enabled: false` で保持。
4. **アサーション単位の採点 (Fine-grained Assertions)**: 各検証項目（JSON構文、キー適合、禁止文字排除等）のアサーション合否を個別記録し、ケーススコアは `passed_assertions / total_assertions` として算出。
5. **アサーション別失敗内訳レポート**: レポート上で各モデルがどの制約で何回落ちたかを可視化。
6. **生成パラメータの固定とモデル特性**:
   - `temperature=0.0`, `seed=42`, 各ケース定義ごとの `max_output_tokens`。
   - ※ `seed` パラメータについて: `seed=42` は API に確実に送信されますが、プレビューモデルや MoE アーキテクチャ等のモデル側特性により、`temperature=0.0` 指定時でも軽微な出力揺らぎが発生する場合があります。これは既知の制約とし、中央値（Median）および `unstable_cases` 検出により対処します。
7. **レート制限リトライ & スロットリング (Phase 4)**:
   - HTTP 429 (`RESOURCE_EXHAUSTED`) や一時的エラー（503, タイムアウト）に対し、最大 5 回の指数バックオフリトライ（`EVAL_RETRY_MAX`, `EVAL_RETRY_BASE_SEC`）を実施。400 番台の確定エラーは即時失敗。
   - 呼び出し間隔制御 (`EVAL_REQUEST_INTERVAL_SEC` 既定 1.0 秒) によるスロットリング。
8. **測定カバレッジ & 共通ケースマトリクス (Phase 4)**:
   - `case_coverage`（測定成功ケース数/総ケース数）および `trial_coverage` を可視化。マトリクス全セルに `x.x% (満点 a/b, 測定 b/c)` を併記。
   - 全モデルで測定成功したケースのみで公平比較する `common_case_matrix` を提供。
9. **失敗分布分析 (Phase 4)**:
   - ケース間標準偏差 (`score_stddev`)、満点率 (`perfect_case_ratio`)、0点率 (`zero_case_ratio`) を算出し、集中型失敗と分散型失敗を識別。
10. **フォールバック無効モード**: 評価実行時は `allow_fallback=False` とし、ADK/API 失敗時は例外として扱いスコア 0 に混ぜず `status="error"` として明示分離。
11. **モデル事前疎通チェック (`eval/precheck.py`)**: 実行前に 3 回連続 ping リクエストでモデルの応答可能性およびレート制限耐性を検証。
12. **集計時マージガード (`eval/guard.py`)**: `provider_route`, `instruction_hash`, `dataset_version`, `evaluator_version` のいずれかが異なるデータの単一表への統合を禁止（`MergeGuardViolationError` 送出）。

| カテゴリ | ケース数 | 難易度傾斜 | 評価内容・検証ロジック |
| :--- | :---: | :---: | :--- |
| **`structured_output`** | 10 | basic: 3<br/>inter: 4<br/>adv: 3 | JSON スキーマ厳格検証。Markdown コードブロック有無、キー完全一致、ネスト・配列・型適合アサーション。 |
| **`negative_constraint`** | 10 | basic: 4<br/>inter: 3<br/>adv: 3 | 禁止単語・特定文字除外（AI、カタカナ、数字、句読点、敬語、助詞「の」等の完全排除）アサーション。 |
| **`multi_step_reasoning`** | 10 | basic: 3<br/>inter: 4<br/>adv: 3 | 複数段階の論理矛盾解決・旅程スケジュール判定・複数税率計算・シフト割当・最適化計算の正解値アサーション。 |
| **`long_context_retrieval`** | 2 (保留) | inter: 1<br/>adv: 1 | （`enabled: false` として保持）数千字の文脈内に埋め込まれた Needle の抽出一致。 |
| **`ambiguous_intent`** | 2 (保留) | basic: 1<br/>inter: 1 | （`enabled: false` として保持）前提確認・選択肢提示のパターン判定。 |

### 5.2 評価データの出力スキーマ & 計測メトリクス
評価結果は、後から任意の N 候補モデルを追加してもスキーマ変更が不要な**行指向・モデル独立データ構造 (`records`)** および**実費・所要時間の完全トレース**を備えて永続化されます。

- **ファイル出力場所**: `backend/eval/results/`
- **保存成果物**:
  - `eval_raw_<timestamp>.json`: 全試行のローデータ
    - `batch_meta`: `run_id`, `started_at`, `completed_at`, `duration_sec`, `total_cost_usd`, `provider_route`, `location`, `trials_per_case`, `temperature`, `seed`, `dataset_version`, `evaluator_version`, `models`, `skipped_models`
    - `coverage_metrics`: モデル・カテゴリ別のケース・試行カバレッジ
    - `common_case_matrix`: 全モデル共通測定ケース比較表
    - `records`: 1 試行 1 レコードの行指向フラット配列 (`run_id`, `trial_index`, `case_id`, `category`, `model_id`, `score`, `latency_ms`, `prompt_tokens`, `candidate_tokens`, `cost_usd`, `retry_count`, `instruction_hash`, `dataset_version`, `evaluator_version`, `status`, `error_type`, `raw_output`, `reasons`, `assertions`)
    - `case_summary`: (case, model) 別の中央値、最小/最大スコア、不安定判定
    - `category_matrix`: カテゴリ別スコアマトリクス（カバレッジ・失敗分布付き）
    - `assertion_failures`: モデル・カテゴリ別のアサーション失敗内訳
    - `unstable_cases`: 試行間で結果が割れた要精査ケース一覧
    - `unmeasured_cases`: 全試行エラーとなった未測定ケース一覧
  - `eval_report_<timestamp>.md` / `eval_report_latest.md`: 自動生成マークダウンレポート（カバレッジ一覧、マトリクス、共通ケースマトリクス、失敗分布、アサーション失敗内訳、各ケース詳細）
  - `eval_matrix_analysis.md`: モデル × カテゴリの客観的比較マトリクス & 差分分析レポート

---

## 6. 実トラフィック蓄積とリプレイ評価基盤 (`backend/eval/traffic/`)

### 6.1 系統対比と位置づけ
実トラフィック蓄積・リプレイ評価は、固定データセットによるベンチマーク（第5章）とは**目的・入力・実行頻度の異なる独立系統**です。

| 系統 | 目的 | 入力 | 実行頻度 |
| :--- | :--- | :--- | :--- |
| **Golden dataset (第5章)** | 現行構成の劣化検知・回帰テスト | 固定データセット (30+ cases) | デプロイ時・定期 CI |
| **リプレイ評価 (第6章)** | 候補モデル/プロンプトへの切り替え判断 | 蓄積された本番実トラフィック | 候補検討期間のみ随時実行 |

> **⚠️ 運用上の重要注意事項**:
> 1. **常時稼働ではない**: リプレイ実行ジョブは常時稼働させるものではなく、新モデルやプロンプト変更の検討期間中のみ実行します。
> 2. **事前の蓄積開始が必須**: リプレイ評価は蓄積された過去の対話データを前提とするため、**評価の必要が生じる前から蓄積を稼働させておく必要があります**（過去のクエリを遡って生成・取得することはできません）。

### 6.2 トラフィック蓄積仕様 (`eval/traffic/store.py`)
- **蓄積ファイル場所**: `backend/eval/traffic/data/traffic_log.jsonl` (**Git 管理外**)
- **蓄積スキーマ (11項目)**:
  - `query_id` (一意ID), `timestamp` (ISO日時), `session_id` (セッション識別子), `input_text` (ユーザー入力)
  - `conversation_context` (直前までの会話履歴 `[{"role": "user"|"assistant", "text": "..."}]`)
  - `output_text` (返却応答), `model_id` (使用モデル), `provider_route` (`vertex_ai` / `ai_studio`)
  - `instruction_hash` (指示ハッシュ), `generation_config` (生成パラメータ), `latency_ms` (レイテンシ)
- **個人情報保護 (PII Masking)**:
  - `default_pii_masking_hook` により、メールアドレス (`[EMAIL]`) および電話番号 (`[PHONE]`) を保存前に自動マスキング。
  - > ⚠️ **注意**: 現行のマスキング実装はデモ・検証用途の基本フックです。氏名、住所、クレジットカード番号、銀行口座番号、社内固有の機密情報等には未対応であるため、**本番商用環境で運用する場合はマスキング対象のルール拡張や専用 DLP (Data Loss Prevention) 連携が必須**です。

### 6.3 リプレイ実行ジョブ仕様 (`eval/traffic/replay.py`)
- **N 候補の一括比較**: 単一の実行ジョブで 3 候補以上の `ReplayCandidate`（モデル識別子・システムプロンプト・生成パラメータの組み合わせ）を指定可能。
- **データ抽出条件**: 期間指定 (`start_time`, `end_time`)、件数上限 (`limit`)、サンプリング率 (`sample_ratio`) による抽出。
- **スキーマ統一**: Phase 1.4 と完全互換な出力レコードに `source="replay"` および `candidate_id` を付与して永続化。消費トークン数・所要時間・概算コストを記録。

### 6.4 決定論的差分分析仕様 (`eval/traffic/diff_analyzer.py`)
LLM-as-a-judge（主観的評価）を一切介さず、100% 決定論的なメトリクスで候補間の差異を算出・比較レポート生成：
- **完全一致率**: 現行本番出力文字列との完全一致割合 (`exact_match_ratio`)
- **平均類似度**: レーベンシュタイン編集距離を正規化した出力類似度の平均値 (0.0〜1.0)
- **JSON 妥当性率**: 出力から Markdown を除いたテキストが JSON 構文として有効である割合
- **CodeBlock 混入率**: Markdown バッククォート (```) の混入割合
- **出力長・レイテンシ統計**: 平均文字長、平均所要時間 (ms)

> 💡 **指標設計の意図 (JSON 妥当性率と CodeBlock 混入率の分離)**:
> **JSON 妥当性率と CodeBlock 混入率は、意図的に独立した観点として定義されています。**
> - **JSON 妥当性率**: 出力の「中身の構造的な正しさ」を測定（Markdown を除去した状態で `json.loads` できるか）。
> - **CodeBlock 混入率**: 出力形式に関する「指示の遵守（Markdown なしで純粋な JSON のみを返す制約）」を測定。
> 
> コードブロックで囲まれた有効な JSON は、JSON 妥当性率では合格、CodeBlock 混入率では不合格として計上されます。この分離により、「構造は正しく生成できているが出力形式の指示に追従できていない」という失敗パターンを正確に識別・分析できます（`eval/evaluator.py` のアサーション設計とも完全に整合）。

### 6.5 動的モデルルーティング仕様 (`eval/traffic/router.py`)

ユーザー入力プロンプトのトピック、意図、複雑性、対話属性をゼロ遅延で解析し、最適な Gemini モデルへリクエストを動的に振り分ける Contextual Dynamic Router を提供します。

```mermaid
graph TD
    UserQuery[ユーザー入力クエリ] --> Router[DynamicRouter: 意図・難易度解析]
    Router -->|超難問・先端理論・数学証明| M4[gemini-4-argon<br/>最上位推論・極限タスク]
    Router -->|高度推論・政策試算・コード設計| M38[gemini-3.8-flash<br/>標準推論・万能ベースライン]
    Router -->|日常会話・共感・即答・簡単FAQ| M35[gemini-3.5-flash-lite<br/>超高速・低コスト・高共感]
```

- **3段階ルーティング基準 (3-Tier Routing Rules)**:
  1. **【最上位推論モデル】`gemini-4-argon`**:
     - 判定キーワード/パターン: `めちゃ難しい`, `極めて難解`, `超難問`, `P対NP問題`, `計算量理論`, `量子誤り訂正`, `トポロジカル量子`, `Byzantine Fault Tolerance (BFT)`, `零知識証明 (ZKP)`, `形式検証`, `フェルマー予想`, `モジュラー性定理` 等。
     - カテゴリ: `extreme_reasoning`
  2. **【高度推論モデル】`gemini-3.8-flash` (標準ベースライン)**:
     - 判定キーワード/パターン: `マクロ経済`, `財政`, `インフレ`, `減税影響試算`, `数理モデル`, `Python asyncio/並行並列`, `CAP定理`, `Paxos/Raft`, `医療法/医師法ガイドライン`, 長文クエリ (>120文字)。
     - カテゴリ: `complex_reasoning`, `policy_analysis`, `technical_code`
  3. **【高速・高共感モデル】`gemini-3.5-flash-lite`**:
     - 判定キーワード/パターン: `こんにちは`, `ありがとう`, `レシピ/食材`, `家計/やりくり節約`, `疲れた/励まして`, 短文FAQ。
     - カテゴリ: `casual_chat`, `empathy_support`, `quick_faq`

- **API連携**:
  - `POST /api/chat` で `routing_mode: "auto"` または `compare_model: "dynamic-router"` を指定時に自動発動。
  - レスポンスに `routed_info: { "model_id": string, "category": string, "reason": string }` を含めて返却。
  - フロントエンド UI（ChatMessage コンポーネント）に `🧭 動的ルーティング: <モデル名> (<判定理由>)` バッジを美しく表示。

### 6.6 Gemini Batch API (50% OFF) FinOps 連携仕様 (`eval/traffic/batch.py`)

蓄積された生トラフィックログから、Google Cloud Vertex AI / Gemini Batch API 向けのリクエストファイル（JSONL）を自動生成し、通常オンデマンドの【50% OFF（半額）】でオフライン再評価を実行・試算する FinOps モジュール。

- **1,000円あたりの検証可能クエリ件数 (`capacity_for_1000_jpy`)**:
  - `gemini-3.5-flash-lite`: 1,000 円（約 6.67 USD）で **約 10 万 〜 19 万件** のバッチ推論が可能。
  - `gemini-3.8-flash`: 1,000 円で **約 5 万件** のバッチ推論が可能。
- **提供エンドポイント**:
  - `GET /api/eval/batch/finops`: コスト削減試算（オンデマンド vs バッチ50%OFF、1,000円あたりの検証力）および Markdown レポートの取得。
  - `POST /api/eval/batch/submit`: 蓄積トラフィックからバッチジョブ（JSONLファイル生成 & 実行）をキック。
- **フロントエンド UI (`BatchFinOpsModal.tsx`)**:
  - ヘッダーの `💰 バッチFinOps` ボタンからワンクリックで開くモーダル。
  - 50% OFF バッジ、1,000円での処理可能件数のハイライトカード、コスト比較表、バッチジョブ実行ボタンを完備。
  - **ジョブ完了時の決定論的品質 & 回帰チェック表示**:
    - `書式エラー`: 0 件 (100% 準拠)
    - `現行整合性`: 84.5% (レーベンシュタイン類似度)
    - `平均文字長`: 345 字 (長文化・トークン浪費なし)
    - `429 エラー`: 0 件 (バッチ専用クォータによる耐性)
  - **生データ Before / After プレビュー**:
    - 各クエリに対する現行本番モデルの回答とバッチ新モデルの回答を左右比較してインライン表示。

---

## 7. 仕様更新チェックリスト（開発者・AI 共通運用ルール）

ソースコードに変更を加えた際は、以下の項目を確認し、本 `SPECIFICATION.md` を更新してください：

- [ ] **エンドポイントの追加・変更**: `3.3 REST API エンドポイント仕様` を更新したか
- [ ] **環境変数の追加・変更**: `3.2 環境変数仕様` を更新したか
- [ ] **モデルやプロンプト仕様の変更**: `1. システム全体概要` または `3.4 Agent 実行仕様` を更新したか
- [ ] **UI / フロントエンド機能の追加・変更**: `4. フロントエンド仕様` を更新したか
- [ ] **評価ケース・採点ルールの追加・変更**: `5. LLM ベンチマーク評価基盤仕様` を更新したか
- [ ] **トラフィック蓄積・リプレイ仕様の変更**: `6. 実トラフィック蓄積とリプレイ評価基盤` を更新したか
- [ ] **日本語コメント & Docstring**: 引数・戻り値・処理意図・外部参照のコメントをコード側で同期更新したか
