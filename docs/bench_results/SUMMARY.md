# 東京 vs 大阪リージョン（Cloud Run × Vertex AI Gemini）レイテンシ実測レポート

> **Google Cloud Advent Calendar 2026（12/2 公開記事向け検証データ）**

## 1. 測定環境・条件
- **測定日時**: `2026-12-01 23:45〜23:55 JST`
- **クライアント発信元**: 東京ローカルPC（macOS / `httpx` HTTP/1.1 Keep-Alive 接続再利用）
- **対象リポジトリ**: `shu-kob/adk-agent-chat` (`backend/` FastAPI + Google ADK `2.15.1` + `google-genai` `2.34.0`)
- **GCP プロジェクト**: `marine-access-331406`
- **使用モデル**: **`gemini-3.5-flash`**（全パターン統一、`temperature=0.0`, `thinking_budget=0`）
- **Cloud Run 構成**: `--min-instances=1`, `--max-instances=2`, `--cpu=1`, `--memory=512Mi`, `--no-allow-unauthenticated`（Bearer Identity Token 認証）
- **試行回数**: 各パターン × 各プロンプト条件につき **ウォームアップ 3回（集計除外）＋ 本計測 20回**（計 184 リクエスト、時間帯による Vertex AI 側の負荷変動バイアスを排除するため `P1→P2→P3→P4` の交互ラウンドロビンで実行）

---

## 2. クライアント〜Cloud Run 純粋ネットワーク遅延（Gemini 除外ベースライン）

Gemini 推論を含まない `GET /api/health`（Keep-Alive 10回）および新規ソケット接続時の TCP + TLS ハンドシェイク（コールド8回）の計測結果です。

| パターン | Cloud Run リージョン | 新規 TCP Connect p50 (ms) | 新規 TLS Handshake p50 (ms) | コールド接続合計 p50 (ms) | Keep-Alive `/api/health` RTT p50 / p95 (ms) | 東京CR比の純粋RTT差 (p50) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **① 東京CR (`an1`) → 東京Gemini (`an1`)** | `asia-northeast1` | 10.53 | 16.02 | **24.69** | **20.36** / 22.66 | 基準 (0.00 ms) |
| **② 大阪CR (`an2`) → 東京Gemini (`an1`)** | `asia-northeast2` | 10.96 | 16.48 | **27.41** | **28.02** / 38.37 | **+7.66 ms** |
| **③ 東京CR (`an1`) → `global` Gemini** | `asia-northeast1` | 10.88 | 15.51 | **26.95** | **22.19** / 26.64 | +1.83 ms |
| **④ 大阪CR (`an2`) → `global` Gemini** | `asia-northeast2` | 10.39 | 13.92 | **24.10** | **27.31** / 52.65 | **+6.95 ms** |

### ネットワーク物理特性の考察（GFE Anycast の効果）
- **TCP / TLS ハンドシェイク時間は東京 Cloud Run も大阪 Cloud Run もほぼ同一（約 10.5ms / 15.5ms、合計 ~25ms）**:
  `*.run.app` は Google Front End (GFE) の Anycast IP で終端されるため、大阪リージョン (`asia-northeast2`) の Cloud Run を呼び出しても、**TCP 接続および TLS ハンドシェイク自体は最寄りの東京エッジ PoP で完結**しています（公衆インターネットを大阪まで何往復もして TLS ネゴシエーションするわけではない）。
- **Keep-Alive 後の `/api/health` 往復で初めて東京↔大阪間の距離差 `+7.0〜7.7 ms` が現れる**:
  東京エッジ GFE で終端された後、Google の内部エッジネットワーク経由で大阪リージョンの Cloud Run コンテナまで往復する物理距離（直線約 400km・光ファイバ経路往復約 1,000km 相当）が **約 `7.7 ms`** として正確に観測されています。

---

## 3. 本計測サマリー（`POST /api/chat`）

### 3-1. Short プロンプト（短文固定応答：`max_output_tokens=16`, `temperature=0.0`, `thinking_budget=0`）

| パターン | E2E p50 (ms) | E2E p95 (ms) | E2E 平均 ± SD (ms) | E2E 最小 / 最大 (ms) | Client↔CR 網 p50 (ms) | CR↔Gemini (`server_gemini_ms`) p50 / p95 (ms) | エラー率 / 429 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **① 東京CR (`an1`) → 東京Gemini (`an1`)** | **781.3** | **971.2** | 794.9 ± 107.5 | 627.3 / 1,012.4 | 54.67 | **717.6** / 892.7 | 0.0% (0/20) / 429:0 |
| **② 大阪CR (`an2`) → 東京Gemini (`an1`)** | **825.5** | **982.0** | 830.9 ± 116.5 | 635.6 / 1,076.4 | 53.65 | **746.7** / 947.8 | 0.0% (0/20) / 429:0 |
| **③ 東京CR (`an1`) → `global` Gemini** | **879.7** | **9,715.4** | 2,597.0 ± 4,178.4 | 671.2 / 17,871.2 | 46.49 | **810.1** / 9,680.5 | 0.0% (0/20) / 429:0 |
| **④ 大阪CR (`an2`) → `global` Gemini** | **886.2** | **10,773.4** | 3,060.1 ± 7,897.4 | 710.5 / 35,606.0 | 42.01 | **821.5** / 10,742.6 | 0.0% (0/20) / 429:0 |

### 3-2. Medium プロンプト（日本語200〜300文字説明：`max_output_tokens=512`, `temperature=0.0`, `thinking_budget=0`）

| パターン | E2E p50 (ms) | E2E p95 (ms) | E2E 平均 ± SD (ms) | E2E 最小 / 最大 (ms) | Client↔CR 網 p50 (ms) | CR↔Gemini (`server_gemini_ms`) p50 / p95 (ms) | エラー率 / 429 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **① 東京CR (`an1`) → 東京Gemini (`an1`)** | **1,741.0** | **1,967.0** | 1,766.6 ± 139.4 | 1,513.8 / 2,101.2 | 78.87 | **1,659.0** / 1,863.1 | 0.0% (0/20) / 429:0 |
| **② 大阪CR (`an2`) → 東京Gemini (`an1`)** | **1,709.5** | **1,979.4** | 1,751.9 ± 167.3 | 1,492.7 / 2,274.4 | 86.94 | **1,644.3** / 1,858.5 | 0.0% (0/20) / 429:0 |
| **③ 東京CR (`an1`) → `global` Gemini** | **1,843.1** | **22,382.9** | 5,088.1 ± 7,720.2 | 1,534.5 / 28,809.2 | 53.00 | **1,757.2** / 22,249.9 | 0.0% (0/20) / 429:0 |
| **④ 大阪CR (`an2`) → `global` Gemini** | **1,781.5** | **4,824.6** | 3,688.9 ± 8,150.6 | 1,510.8 / 38,287.5 | 79.69 | **1,710.1** / 4,694.4 | 0.0% (0/20) / 429:0 |

---

## 4. 比較グラフ

### 4-1. 区間別レイテンシ積み上げ比較（p50 中央値 ＋ p95 バッジ ＋ 純粋インフラ遅延）
![区間別レイテンシ積み上げ比較](./region_latency_stacked_bar.png)

### 4-2. レイテンシ分布比較（箱ひげ図 ＋ 全試行プロット）
![レイテンシ分布比較（箱ひげ図）](./region_latency_boxplot.png)

---

## 5. 番外検証：大阪リージョン (`asia-northeast2`) の Vertex AI Gemini 提供状況

- **API 一覧調査 (`client.models.list()`)**:
  - `asia-northeast1`（東京）：`gemini-3.5-flash`, `gemini-2.5-flash`, `gemini-2.5-pro` が利用可能。
  - `asia-northeast2`（大阪）：**Gemini パブリッシャーモデル 0 件（未提供）**。
- **実機疎通 (`adk-bench-os-os`: `CLOUD_RUN_REGION=asia-northeast2`, `GOOGLE_CLOUD_LOCATION=asia-northeast2`)**:
  - `X-Gemini-Status: failed_precondition_400`
  - エラー内容: `400 FAILED_PRECONDITION. {'error': {'code': 400, 'message': 'Precondition check failed.', 'status': 'FAILED_PRECONDITION'}}`
- **設計上の結論**:
  関西拠点向けや国内 DR（ディザスタリカバリ）用途で Cloud Run を大阪 (`asia-northeast2`) に配置する場合、国内データレジデンシーを維持する Gemini 接続先は **東京 (`asia-northeast1`) 一択** となります。

---

## 6. 記事向けの主要ファインディングまとめ（結論）

1. **「大阪 Cloud Run → 東京 Gemini（Google 内部バックボーン経由）」のオーバーヘッドは極めて小さい**
   - Short プロンプトにおける `server_gemini_ms` p50 は、①東京CR→東京Gemini の **`717.6 ms`** に対し、②大阪CR→東京Gemini は **`746.7 ms`（差 `+29.1 ms`）**。
   - E2E p50 でも **`781.3 ms` vs `825.5 ms`（差 `+44.2 ms`、比率にして約 `+5.6%`）** に収まり、Medium プロンプト（約1.7秒）では LLM トークン生成時間の揺らぎ（±140ms）の中に完全に吸収されて体感差ゼロ（`1,741.0 ms` vs `1,709.5 ms`）となりました。
2. **「パブリックインターネットから大阪 Cloud Run に入る」際も GFE Anycast が東京エッジで TLS を終端する**
   - 東京PCから大阪 Cloud Run を叩いても TLS ハンドシェイクは東京エッジで完結（約 `25 ms`）し、東京↔大阪間の距離ペナルティは Keep-Alive `/api/health` 実測で **`+7.0〜7.7 ms`** のみです。
3. **レイテンシ安定性（p95 テール遅延）では `asia-northeast1` リージョン指定が `global` を圧倒**
   - エラー率・HTTP 429 発生率はいずれのパターンも **`0.0%`（0件）** でしたが、`global` エンドポイント（③・④）は p50 こそ `+90〜100 ms` 増（北米等の海外リージョンへのルーティング相当）であるものの、**p95 が `4.8秒〜22.4秒`（最大 `38.3秒`）へと大きく跳ねるテール遅延スパイク**が 20 試行中 2〜6 回発生しました。
   - 対して東京リージョン (`asia-northeast1`) 指定（①・②）は、Short で **全40試行が `1.08秒` 以内（p95: `971〜982 ms`）**、Medium でも **全40試行が `2.28秒` 以内（p95: `1,967〜1,979 ms`）** と抜群に安定しており、対話UX重視のチャットアプリではリージョン明示指定（`asia-northeast1`）が明確に有利です。

---

## 7. クリーンアップ（課金防止用 Cloud Run サービス・イメージ削除コマンド）

検証用の 4 サービスは `--min-instances=1` で稼働しているため、検証完了後は以下のコマンド（または同梱の `bash docs/bench_results/cleanup_cloud_run.sh`）を実行して削除してください。

```bash
# 1. 東京リージョン (asia-northeast1) の検証用 Cloud Run サービス削除
gcloud run services delete adk-bench-tk-tk --project=marine-access-331406 --region=asia-northeast1 --quiet
gcloud run services delete adk-bench-tk-gl --project=marine-access-331406 --region=asia-northeast1 --quiet

# 2. 大阪リージョン (asia-northeast2) の検証用 Cloud Run サービス削除
gcloud run services delete adk-bench-os-tk --project=marine-access-331406 --region=asia-northeast2 --quiet
gcloud run services delete adk-bench-os-gl --project=marine-access-331406 --region=asia-northeast2 --quiet
gcloud run services delete adk-bench-os-os --project=marine-access-331406 --region=asia-northeast2 --quiet

# 3. Artifact Registry の検証用コンテナイメージ削除
gcloud artifacts docker images delete \
  asia-northeast1-docker.pkg.dev/marine-access-331406/cloud-run-source-deploy/adk-region-bench:v1 \
  --delete-tags --quiet
```
