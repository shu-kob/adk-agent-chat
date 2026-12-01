<!--
==============================================================================
はてなブログ投稿用 下書き（Markdownモード用）
タイトル案（お好みで選んでタイトル欄に貼り付けてください）:
  案1: 東京 vs 大阪リージョンで Cloud Run × Vertex AI Gemini のレイテンシを測ろうとしたら大阪Geminiがまだ無かったので、測れるものを全部測っておいた話
  案2: 【実測】大阪Cloud Runから東京Geminiを叩くと何ms遅くなる？ GFE・バックボーン・globalエンドポイントのレイテンシ徹底検証
  案3: Cloud Run（東京・大阪）× Vertex AI Gemini のリージョン別レイテンシ実測 — 大阪DR構成と global 指定のリアルな挙動

カテゴリ（タグ）案:
  GoogleCloud, CloudRun, VertexAI, Gemini, AdventCalendar2026
==============================================================================
-->

この記事は **Google Cloud Advent Calendar 2026** の 2日目の記事です。

こんにちは！普段は Google Cloud（Cloud Run や Vertex AI、Agent Development Kit など）を使って生成AIアプリケーションの開発・評価基盤づくりをしています。

今回の記事のテーマは **「東京（`asia-northeast1`）vs 大阪（`asia-northeast2`）リージョンのレイテンシ実測」** です。

関西拠点向けのシステムや、国内データレジデンシーを守りつつ東西リージョンで DR（ディザスタリカバリ）構成を組むとき、こんな疑問が湧きませんか？

- 「東京のクライアントから**大阪の Cloud Run** に入ると、パブリックインターネット経由でどれくらい遅くなる？」
- 「東京 Cloud Run から大阪 Gemini、あるいは大阪 Cloud Run から東京 Gemini へ **Google のプライベートバックボーン経由**で飛ばすとオーバーヘッドは何 ms？」
- 「最近よく使う `GOOGLE_CLOUD_LOCATION=global` と、東京リージョン明示指定では実際どれくらい体感差がある？」

「よし、東京と大阪に両方デプロイして全部ガチ計測しよう！」と意気込んでスクリプトを回したのですが……開始5分で衝撃の事実にぶつかりました。

**Vertex AI の Gemini、大阪リージョン（`asia-northeast2`）にはまだ無かったんです。**

一瞬企画倒れかと思いましたが、「いや待てよ、**『大阪には Cloud Run は置けるけど Gemini はまだ無い』という事実こそ、国内DR設計で絶対に踏むポイントでは？** そして『大阪 Cloud Run → 東京 Gemini』や『東京/大阪 Cloud Run → `global`』は今まさに測っておく価値があるのでは？」と思い直し、**現時点で測れるものを全部実測しておきました**。

<!-- more -->

[:contents]

---

## 先に結論（忙しい人向け 4行まとめ）

1. **大阪リージョン（`asia-northeast2`）に Gemini エンドポイントはまだ無い**：`GOOGLE_CLOUD_LOCATION=asia-northeast2` を指定すると `400 FAILED_PRECONDITION` になる。国内完結の DR 構成を組むなら **「大阪 Cloud Run → 東京 Gemini（`asia-northeast1`）」** が現実解。
2. **大阪 Cloud Run への通信も TLS ハンドシェイクは東京エッジで終わる**：`*.run.app` は最寄りの Google Front End（GFE）Anycast で終端されるため、初回 TCP+TLS 接続時間は東京・大阪とも **約 25 ms でほぼ同じ**。純粋な東京↔大阪間の往復距離差（`/api/health` 実測）は **わずか `+7.0〜7.7 ms`**。
3. **「大阪 Cloud Run → 東京 Gemini」のバックボーン遅延は実用上ほぼ無視できる**：短文応答（Short）での Gemini 呼び出し時間差（p50）は **`+29.1 ms`**（E2E で `+44.2 ms`）。250文字程度の生成（Medium・約1.7秒）ではトークン生成時間の揺らぎに完全に吸収され、体感差はゼロ。
4. **`asia-northeast1` 指定は `global` より「テール遅延（p95）」が圧倒的に安定**：`global` は中央値（p50）こそ `+90〜100 ms` 程度だが、20回中数回の割合で **10秒〜38秒のスパイク（p95: `4.8s〜22.4s`）** が発生した。対話型チャット本番では `asia-northeast1` 明示指定が断然おすすめ。

---

## 1. 事の発端：大阪リージョンで Gemini を叩くとどうなるか

まず、今回の検証時点で日本の2リージョンおよび `global` に対して `google-genai` SDK から利用可能なモデル一覧（`client.models.list()`）を取得した結果がこちらです。

| Vertex AI ロケーション | Gemini パブリッシャーモデル提供状況 | 利用可能な主な Flash 系モデル |
| :--- | :--- | :--- |
| **`asia-northeast1`（東京）** | 利用可能 | `gemini-3.5-flash`, `gemini-2.5-flash`（※ `lite` 系などは未配備） |
| **`asia-northeast2`（大阪）** | **未提供（0件）** | 全モデルで **`400 FAILED_PRECONDITION`** |
| **`global`（グローバル）** | 利用可能 | `gemini-3.5-flash`, `gemini-2.5-flash`, `flash-lite` ほか最新モデル全般 |

実際に大阪の Cloud Run から `GOOGLE_CLOUD_LOCATION=asia-northeast2` を指定して `generate_content` を呼んでみると、`404 NOT_FOUND` ではなく以下の **`400 FAILED_PRECONDITION`** が返ってきます。

```text
400 FAILED_PRECONDITION.
{'error': {'code': 400, 'message': 'Precondition check failed.', 'status': 'FAILED_PRECONDITION'}}
```

エラーメッセージだけ見ると「リクエストパラメータや IAM 権限がおかしいのかな？」と勘違いしてハマりやすいので要注意です。AutoML やカスタムモデルのエンドポイント等は大阪リージョンでも動きますが、基盤モデルである Gemini のリージョンエンドポイントは現時点では東京（`asia-northeast1`）側を使う必要があります。

---

## 2. 今回の検証対象：測れるもの全部入り「2×2 マトリクス」

大阪 Gemini が無いことを踏まえ、同一のバックエンドコンテナ（FastAPI + Google ADK）を **東京（`asia-northeast1`）** と **大阪（`asia-northeast2`）** の Cloud Run にデプロイし、Vertex AI の接続先を **東京（`asia-northeast1`）** と **`global`** で切り替える計4パターンを計測しました。

```text
【パターン①：基準（東京完結）】
  東京PC ──(GFE東京)──> 東京 Cloud Run (an1) ──(同一リージョン)──> 東京 Gemini (an1)

【パターン②：国内DR・関西エッジ構成（バックボーン経由）】
  東京PC ──(GFE東京→内部網)──> 大阪 Cloud Run (an2) ──(Google内部網)──> 東京 Gemini (an1)

【パターン③：東京CR × global】
  東京PC ──(GFE東京)──> 東京 Cloud Run (an1) ──(Google内部網)──> global Gemini

【パターン④：大阪CR × global】
  東京PC ──(GFE東京→内部網)──> 大阪 Cloud Run (an2) ──(Google内部網)──> global Gemini
```

この組み方をすると、①と②を引き算するだけで以下の2つが綺麗に分離できます。

- **東京PC → 大阪 Cloud Run に入るネットワーク遅延増**（`/api/health` RTT および `Client↔CR 網` 時間）
- **大阪 Cloud Run → 東京 Gemini を Google プライベートバックボーンで往復する遅延増**（サーバー内の `server_gemini_ms`）

### 計測のこだわり（ノイズ排除）

ネットワークの数十ミリ秒の差を見るうえで、コールドスタートやコネクション再確立のノイズが混ざらないよう以下を徹底しました。

- **Cloud Run 構成統一**：4サービス独立デプロイ、`--min-instances=1`、`--cpu=1`、`--memory=512Mi`、`--no-allow-unauthenticated`（Bearer ID トークン認証）
- **使用モデル統一**：東京リージョンと `global` の両方で使える最新世代 Flash モデル **`gemini-3.5-flash`**（`temperature=0.0`、思考トークンによる出力長ブレを排除するため `thinking_budget=0` に固定）
- **サーバー内処理時間のヘッダ可視化**：FastAPI 側で純粋な Gemini 呼び出し時間を測り、レスポンスヘッダ `X-Server-Gemini-Ms` / `X-Server-Total-Ms` として返却（ADK `Runner` および HTTP コネクションプールはプロセス内で再利用）
- **交互ラウンドロビン計測**：時間帯による Vertex AI 側の混雑ブレを排除するため、ウォームアップ3回（除外）の後、`①→②→③→④` を1セットとして **20周（計160本計測＋ウォームアップ24回）** 交互にリクエスト送信
- **2種類のプロンプト条件**：
  - **Short**：`「OK」の2文字のみで返答してください`（`max_output_tokens=16`：ネットワーク差をあぶり出す用）
  - **Medium**：Cloud Run × Vertex AI のメリットを約250文字の日本語1段落で説明（`max_output_tokens=512`：実アプリ体感確認用）

---

## 3. 実測結果①：パブリック網から大阪 Cloud Run に入ると何ms遅い？（GFE の威力）

まずは Gemini を一切呼ばない、**東京のローカルPC ↔ Cloud Run コンテナ間だけの純粋なインフラ遅延**（新規ソケットでの TCP/TLS ハンドシェイク 8回 ＆ Keep-Alive 接続での `GET /api/health` 10回）の結果です。

| パターン | Cloud Run リージョン | 新規 TCP Connect p50 | 新規 TLS Handshake p50 | コールド接続合計 p50 | Keep-Alive `/api/health` RTT p50 / p95 | 東京CR比の純粋RTT差 |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **① 東京CR (`an1`)** | `asia-northeast1` | 10.53 ms | 16.02 ms | **24.69 ms** | **20.36 ms** / 22.66 ms | 基準 (0.00 ms) |
| **② 大阪CR (`an2`)** | `asia-northeast2` | 10.96 ms | 16.48 ms | **27.41 ms** | **28.02 ms** / 38.37 ms | **+7.66 ms** |
| **③ 東京CR (`an1`)** | `asia-northeast1` | 10.88 ms | 15.51 ms | **26.95 ms** | **22.19 ms** / 26.64 ms | +1.83 ms |
| **④ 大阪CR (`an2`)** | `asia-northeast2` | 10.39 ms | 13.92 ms | **24.10 ms** | **27.31 ms** / 52.65 ms | **+6.95 ms** |

これ、個人的にすごく面白いデータでした。

「東京の自宅回線から大阪リージョンの Cloud Run URL（`*.asia-northeast2.run.app`）を叩いたら、パブリックインターネット経由で大阪まで3往復くらいして TCP + TLS ハンドシェイクが遅くなるのでは？」と思いがちなのですが、実測してみると **TCP 接続（約 10.5 ms）も TLS ハンドシェイク（約 15.5 ms）も、東京 Cloud Run と大阪 Cloud Run で全く差がありません**。

理由は Google Cloud の **GFE（Google Front End）Anycast** です。クライアントからは大阪の Cloud Run URL にアクセスしていても、TCP/TLS の終端は一番近い東京のエッジ PoP で即座に完了し、そこから大阪リージョンのコンテナまでは **Google のエッジ〜リージョン間バックボーン**を通って運ばれます。

そして Keep-Alive 確立後の `/api/health` リクエストで初めて見えてくる **`+7.0〜7.7 ms`** という差が、まさに東京エッジ ↔ 大阪データセンター間（往復約 1,000km 相当の光ファイバ伝送＋プロキシ処理）の純粋な物理距離コストです。

---

## 4. 実測結果②：Cloud Run × Gemini 本計測（Short / Medium）

続いて、実際に FastAPI + Google ADK 経由で `gemini-3.5-flash` を呼び出した `POST /api/chat` の計測結果です。

<!-- ▼ はてなブログ貼り付け時：ここに docs/bench_results/region_latency_stacked_bar.png をドラッグ＆ドロップしてください ▼ -->
> **[画像貼り付け位置①：`region_latency_stacked_bar.png`（区間別レイテンシ積み上げ比較）]**

<!-- ▼ はてなブログ貼り付け時：ここに docs/bench_results/region_latency_boxplot.png をドラッグ＆ドロップしてください ▼ -->
> **[画像貼り付け位置②：`region_latency_boxplot.png`（箱ひげ図＋全試行プロット）]**

### Short プロンプト（固定2文字応答：`max_output_tokens=16`）

| パターン | E2E p50 | E2E p95 | E2E 平均 ± SD | E2E 最小 / 最大 | Client↔CR 網 p50 | CR↔Gemini (`server_gemini_ms`) p50 / p95 | エラー / 429 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **① 東京CR → 東京Gemini** | **781.3 ms** | **971.2 ms** | 794.9 ± 107.5 ms | 627.3 / 1,012.4 ms | 54.67 ms | **717.6 ms** / 892.7 ms | 0% / 0件 |
| **② 大阪CR → 東京Gemini** | **825.5 ms** | **982.0 ms** | 830.9 ± 116.5 ms | 635.6 / 1,076.4 ms | 53.65 ms | **746.7 ms** / 947.8 ms | 0% / 0件 |
| **③ 東京CR → `global`** | **879.7 ms** | **9,715.4 ms** | 2,597.0 ± 4,178.4 ms | 671.2 / 17,871.2 ms | 46.49 ms | **810.1 ms** / 9,680.5 ms | 0% / 0件 |
| **④ 大阪CR → `global`** | **886.2 ms** | **10,773.4 ms** | 3,060.1 ± 7,897.4 ms | 710.5 / 35,606.0 ms | 42.01 ms | **821.5 ms** / 10,742.6 ms | 0% / 0件 |

### Medium プロンプト（日本語約250文字説明：`max_output_tokens=512`）

| パターン | E2E p50 | E2E p95 | E2E 平均 ± SD | E2E 最小 / 最大 | Client↔CR 網 p50 | CR↔Gemini (`server_gemini_ms`) p50 / p95 | エラー / 429 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **① 東京CR → 東京Gemini** | **1,741.0 ms** | **1,967.0 ms** | 1,766.6 ± 139.4 ms | 1,513.8 / 2,101.2 ms | 78.87 ms | **1,659.0 ms** / 1,863.1 ms | 0% / 0件 |
| **② 大阪CR → 東京Gemini** | **1,709.5 ms** | **1,979.4 ms** | 1,751.9 ± 167.3 ms | 1,492.7 / 2,274.4 ms | 86.94 ms | **1,644.3 ms** / 1,858.5 ms | 0% / 0件 |
| **③ 東京CR → `global`** | **1,843.1 ms** | **22,382.9 ms** | 5,088.1 ± 7,720.2 ms | 1,534.5 / 28,809.2 ms | 53.00 ms | **1,757.2 ms** / 22,249.9 ms | 0% / 0件 |
| **④ 大阪CR → `global`** | **1,781.5 ms** | **4,824.6 ms** | 3,688.9 ± 8,150.6 ms | 1,510.8 / 38,287.5 ms | 79.69 ms | **1,710.1 ms** / 4,694.4 ms | 0% / 0件 |

---

## 5. データから読み解く3つのポイント

### ポイント①：「大阪 Cloud Run → 東京 Gemini」は全然アリ！
出力トークンを極限まで絞った Short 条件で見ると、①東京完結と②大阪CR経由の差は以下の通りです。

- Cloud Run 内の Gemini 呼び出し時間（`server_gemini_ms` p50）：`717.6 ms` vs `746.7 ms`（**差 `+29.1 ms`**）
- クライアント E2E 合計時間（p50）：`781.3 ms` vs `825.5 ms`（**差 `+44.2 ms`、約 `+5.6%`**）

東京PC →（GFE）→ 大阪CR →（バックボーン）→ 東京Gemini →（バックボーン）→ 大阪CR → 東京PC と、**日本列島を2往復していてもトータル40ms強しか増えません**。
さらに実利用に近い Medium 条件（250文字生成・約 1.7 秒）になると、LLM 自体の推論時間の自然な揺らぎ（標準偏差 ±140〜167 ms）の中に完全に埋もれてしまい、人間が体感できる差はゼロでした。

「既存システムや DB（Cloud SQL / Spanner 等）の DR レプリカが大阪リージョンにある」「関西リージョンに Cloud Run を逃がしたい」という場合でも、Gemini だけ東京リージョン（`asia-northeast1`）を向けておけばレイテンシ面の心配はほぼ不要と言えます。

### ポイント②：`global` エンドポイントの思わぬ落とし穴（p95 テール遅延）
今回一番驚いたのが **③・④ の `global` エンドポイントの挙動**です。

HTTP 429（レート制限）自体は全パターン 0 件だったのですが、箱ひげ図を見ると一目瞭然の通り、`global` エンドポイントでは以下のような二極化が起きました。

- **普段（p50 中央値）**：東京リージョン比で **`+90〜100 ms` 遅い程度**（海外リージョンへのバックボーン往復分と考えられる妥当な差）
- **時折発生するスパイク（p95 / 最大値）**：20試行中 2〜6 回の頻度で、応答が **10秒〜38秒** まで引っ張られる現象が東京CR・大阪CRの双方で発生（内部的なバックエンド振り分けやリトライ挙動の影響と推測されます）

一方、`GOOGLE_CLOUD_LOCATION=asia-northeast1` を明示した ①・② は、Short の全40試行がすべて **1.08秒以内（p95: `971〜982 ms`）**、Medium の全40試行がすべて **2.28秒以内（p95: `1,967〜1,979 ms`）** にビタッと収まりました。

### ポイント③：クライアント接続再利用（Keep-Alive）の大切さ
ちなみに計測前の予備テストで気づいたのですが、バックエンド内でリクエストのたびに `genai.Client(vertexai=True, ...)` を毎回インスタンス化し直していると、Cloud Run ↔ Vertex AI 間で毎回 TCP/TLS ハンドシェイクが走り、リージョン間距離のペナルティが何倍にも増幅されます。
ADK の `Runner` や `genai.Client` をシングルトン／キャッシュで保持して HTTP コネクションプールを再利用することが、リージョン跨ぎ構成では特に効いてきます。

---

## 6. まとめ：用途別おすすめリージョン構成

今回の実測結果を踏まえた、現時点での Cloud Run × Vertex AI Gemini のリージョン設計指針まとめです。

| ユースケース | おすすめ構成 | 理由 |
| :--- | :--- | :--- |
| **通常の国内向け Web / チャット本番** | **東京CR (`an1`) → 東京Gemini (`an1`)** | 最短レイテンシ ＆ p95 テール遅延が圧倒的に安定 |
| **関西ワークロード連携 / 東京障害時の DR 構成** | **大阪CR (`an2`) → 東京Gemini (`an1`)** | 大阪Geminiは未提供（`400`エラー）だが、東京Geminiへバックボーン経由で飛ばしても遅延増は数十msで実用十分 |
| **東京未提供の最新 Preview モデル試用 / バッチ処理** | **東京CR (`an1`) → `global`** | 利用可能モデルが最も豊富＆クォータ面で有利。ただし同期チャットで使う場合はタイムアウト設計に注意 |

いつか大阪リージョン（`asia-northeast2`）にも Gemini エンドポイントが来たあかつきには、今回作った計測スクリプト（`bench_region_latency.py`）で「真・大阪完結パターン」をリベンジ計測したいと思います！

（※ 検証に使った `--min-instances=1` の Cloud Run サービス5本は、計測直後にきっちり `gcloud run services delete` でお片付けしました。お財布大事！）

明日の **Google Cloud Advent Calendar 2026** 3日目の記事もお楽しみに！
