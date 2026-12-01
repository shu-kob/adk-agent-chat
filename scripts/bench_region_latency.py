#!/usr/bin/env python3
"""
東京 vs 大阪リージョン（Cloud Run × Vertex AI Gemini）レイテンシ実測スクリプト
(scripts/bench_region_latency.py)

【役割】
- 東京のローカルPCから、東京 (`asia-northeast1`) および大阪 (`asia-northeast2`) にデプロイされた
  Cloud Run バックエンド (`POST /api/chat`) に対して HTTP リクエストを送信し、区間別レイテンシを実測する。
- 以下の計測指標を分離・記録する:
  1. E2E合計時間 (`e2e_ms`): クライアント送信〜レスポンス受信完了
  2. クライアント〜Cloud Run間ネットワーク時間 (`client_net_ms`): `e2e_ms - server_total_ms`
     （併せて `httpx` トレースによる `ttfb_ms` および生ソケットによる `tcp_connect_ms` / `tls_handshake_ms`、`GET /api/health` 純粋RTTも計測）
  3. Cloud Run〜Vertex AI間時間 (`server_gemini_ms`): `X-Server-Gemini-Ms` ヘッダ値
  4. エラー率 / HTTP 429 (レート制限) 発生有無 / 大阪Gemini (`asia-northeast2`) 400エラー挙動
- 計測結果を生データ（JSON / CSV）および統計サマリー（Markdown）として `docs/bench_results/` に出力する。
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import socket
import ssl
import statistics
import subprocess
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional

import httpx


# ==============================================================================
# プロンプト条件定義 (Short / Medium)
# ==============================================================================
PROMPT_PROFILES: Dict[str, Dict[str, Any]] = {
    "short": {
        "label": "Short（短文固定応答）",
        "message": "「OK」の2文字のみで返答してください。句読点や記号、説明は一切含めないでください。",
        "max_output_tokens": 16,
        "temperature": 0.0,
        "thinking_budget": 0,
    },
    "medium": {
        "label": "Medium（日本語200〜300文字説明）",
        "message": (
            "Google CloudのCloud RunとVertex AI（Gemini）を組み合わせて企業向け生成AIシステムを"
            "構築するメリットを、スケーラビリティ・運用負荷・セキュリティの3点に触れつつ"
            "250文字程度の日本語1段落で簡潔に説明してください。"
        ),
        "max_output_tokens": 512,
        "temperature": 0.0,
        "thinking_budget": 0,
    },
}


def get_identity_token() -> str:
    """
    `gcloud auth print-identity-token` を実行し、Cloud Run IAM 認証用の Bearer ID トークンを取得する。
    環境変数 `BENCH_IDENTITY_TOKEN` が設定されている場合はそれを優先使用する。

    :return: Google Identity Token 文字列
    :raises RuntimeError: トークン取得失敗時
    """
    env_token = os.getenv("BENCH_IDENTITY_TOKEN", "").strip()
    if env_token:
        return env_token

    env = os.environ.copy()
    existing_metric = env.get("CLOUDSDK_METRICS_ENVIRONMENT", "").strip()
    env["CLOUDSDK_METRICS_ENVIRONMENT"] = (
        f"{existing_metric} datacloud.antigravity".strip()
    )
    res = subprocess.run(
        ["gcloud", "auth", "print-identity-token"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"Identity token の取得に失敗しました: {res.stderr.strip()}")
    return res.stdout.strip()


def percentile(sorted_values: List[float], p: float) -> float:
    """
    ソート済み数値リストから線形補間によるパーセンタイル値 (p: 0〜100) を算出する。

    :param sorted_values: 昇順ソート済みの float リスト
    :param p: パーセンタイル (例: 50.0, 95.0)
    :return: パーセンタイル値 (空リストの場合は 0.0)
    """
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_values[int(k)]
    return sorted_values[f] * (c - k) + sorted_values[c] * (k - f)


def summarize_series(values: List[float]) -> Dict[str, float]:
    """
    数値系列の代表統計量 (count, mean, std, min, p50, p95, max) を算出する。

    :param values: 計測値リスト (ms)
    :return: 統計量辞書
    """
    if not values:
        return {
            "count": 0,
            "mean": 0.0,
            "std": 0.0,
            "min": 0.0,
            "p50": 0.0,
            "p95": 0.0,
            "max": 0.0,
        }
    s = sorted(values)
    return {
        "count": len(s),
        "mean": round(statistics.mean(s), 2),
        "std": round(statistics.stdev(s), 2) if len(s) >= 2 else 0.0,
        "min": round(s[0], 2),
        "p50": round(percentile(s, 50.0), 2),
        "p95": round(percentile(s, 95.0), 2),
        "max": round(s[-1], 2),
    }


def measure_tcp_tls_handshake(url: str, trials: int = 8) -> Dict[str, Any]:
    """
    対象 Cloud Run URL のホストに対して新規ソケット接続＋TLSハンドシェイクを実行し、
    コールド接続時の純粋な TCP Connect 時間および TLS Handshake 時間を計測する。

    :param url: Cloud Run サービスのベース URL (`https://...`)
    :param trials: 試行回数（初回1回はDNSキャッシュウォームアップとして除外し残りから集計）
    :return: TCP / TLS ハンドシェイク統計辞書
    """
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname
    port = parsed.port or 443
    if not host:
        raise ValueError(f"Invalid URL: {url}")

    ctx = ssl.create_default_context()
    tcp_samples: List[float] = []
    tls_samples: List[float] = []
    peer_ips: List[str] = []

    for i in range(trials + 1):
        t_tcp0 = time.perf_counter()
        raw_sock = socket.create_connection((host, port), timeout=10.0)
        tcp_ms = (time.perf_counter() - t_tcp0) * 1000.0
        peer_ip = raw_sock.getpeername()[0]

        t_tls0 = time.perf_counter()
        with ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock:
            tls_ms = (time.perf_counter() - t_tls0) * 1000.0
            _ = tls_sock.version()

        if i >= 1:  # 初回はローカルDNS解決ブレを除外
            tcp_samples.append(tcp_ms)
            tls_samples.append(tls_ms)
            if peer_ip not in peer_ips:
                peer_ips.append(peer_ip)
        time.sleep(0.05)

    return {
        "host": host,
        "resolved_ips": peer_ips,
        "tcp_connect_ms": summarize_series(tcp_samples),
        "tls_handshake_ms": summarize_series(tls_samples),
        "cold_connect_total_ms": summarize_series([a + b for a, b in zip(tcp_samples, tls_samples)]),
    }


def measure_health_rtt(client: httpx.Client, base_url: str, token: str, trials: int = 10) -> Dict[str, Any]:
    """
    Keep-Alive 接続済みの `httpx.Client` を用いて `GET /api/health` の純粋な HTTP 往復時間 (RTT) を計測する。
    Gemini 呼び出しを含まないため、「東京PC ↔ Cloud Run (東京 vs 大阪)」の純粋なインフラ経路差を示す。

    :param client: Keep-Alive 有効な httpx.Client
    :param base_url: Cloud Run サービスのベース URL
    :param token: Identity Token
    :param trials: 本計測試行回数（事前にウォームアップ2回実施）
    :return: ヘルスチェック RTT 統計とレスポンス内容
    """
    headers = {"Authorization": f"Bearer {token}"}
    samples: List[float] = []
    health_meta: Dict[str, Any] = {}

    for i in range(trials + 2):
        t0 = time.perf_counter()
        resp = client.get(f"{base_url.rstrip('/')}/api/health", headers=headers)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code == 200 and not health_meta:
            health_meta = resp.json()
        if i >= 2 and resp.status_code == 200:
            samples.append(elapsed_ms)
        time.sleep(0.05)

    return {
        "health_response": health_meta,
        "warm_http_rtt_ms": summarize_series(samples),
    }


def send_single_chat_probe(
    client: httpx.Client,
    base_url: str,
    token: str,
    pattern_id: str,
    pattern_label: str,
    prompt_key: str,
    prompt_cfg: Dict[str, Any],
    phase: str,
    trial_index: int,
) -> Dict[str, Any]:
    """
    `POST /api/chat` を1回呼び出し、httpx トレースイベントおよびサーバーレスポンスヘッダから
    詳細な区間別レイテンシメトリクスを収集する。

    :param client: パターン専用の Keep-Alive httpx.Client
    :param base_url: 対象 Cloud Run サービスの URL
    :param token: Bearer Identity Token
    :param pattern_id: パターン識別子 (例: 'P1_tk_tk')
    :param pattern_label: パターン表示名
    :param prompt_key: プロンプト種別 ('short' または 'medium')
    :param prompt_cfg: プロンプト設定辞書
    :param phase: 'warmup' または 'measured'
    :param trial_index: 1始まりの試行番号
    :return: 1試行分の計測レコード辞書
    """
    trace_ts: Dict[str, float] = {}

    def trace_callback(event_name: str, info: Dict[str, Any]) -> None:
        """httpcore の低レイヤ通信イベント時刻を記録するコールバック"""
        trace_ts[event_name] = time.perf_counter()

    # セッション履歴肥大化による入力トークン増加を防ぐため、試行ごとに独立した session_id を発行
    session_id = f"bench-{pattern_id}-{prompt_key}-{phase}-{trial_index}-{uuid.uuid4().hex[:6]}"
    payload = {
        "message": prompt_cfg["message"],
        "session_id": session_id,
        "user_id": "bench_runner",
        "ab_test_mode": "off",
        "routing_mode": "manual",
        "max_output_tokens": prompt_cfg["max_output_tokens"],
        "temperature": prompt_cfg["temperature"],
        "thinking_budget": prompt_cfg["thinking_budget"],
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    t_start = time.perf_counter()
    http_status = 0
    error_detail = ""
    reply_text = ""
    resp_headers: Dict[str, str] = {}

    try:
        resp = client.post(
            f"{base_url.rstrip('/')}/api/chat",
            json=payload,
            headers=headers,
            extensions={"trace": trace_callback},
        )
        e2e_ms = (time.perf_counter() - t_start) * 1000.0
        http_status = resp.status_code
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        if http_status == 200:
            data = resp.json()
            reply_text = data.get("reply", "")
        else:
            error_detail = resp.text[:300]
    except Exception as exc:
        e2e_ms = (time.perf_counter() - t_start) * 1000.0
        error_detail = str(exc)[:300]

    # トレース時刻から TCP / TLS / TTFB を算出 (Keep-Alive 再利用時は tcp/tls は 0.0)
    tcp_ms = 0.0
    if "connection.connect_tcp.started" in trace_ts and "connection.connect_tcp.complete" in trace_ts:
        tcp_ms = (trace_ts["connection.connect_tcp.complete"] - trace_ts["connection.connect_tcp.started"]) * 1000.0

    tls_ms = 0.0
    if "connection.start_tls.started" in trace_ts and "connection.start_tls.complete" in trace_ts:
        tls_ms = (trace_ts["connection.start_tls.complete"] - trace_ts["connection.start_tls.started"]) * 1000.0

    ttfb_ms = e2e_ms
    if "http11.receive_response_headers.complete" in trace_ts:
        ttfb_ms = (trace_ts["http11.receive_response_headers.complete"] - t_start) * 1000.0

    server_gemini_ms = float(resp_headers.get("x-server-gemini-ms", "0.0") or 0.0)
    server_total_ms = float(resp_headers.get("x-server-total-ms", "0.0") or 0.0)
    cloud_run_region = resp_headers.get("x-cloudrun-region", "unknown")
    vertex_location = resp_headers.get("x-vertex-location", "unknown")
    execution_path = resp_headers.get("x-execution-path", "unknown")
    gemini_status = resp_headers.get("x-gemini-status", "unknown" if http_status != 200 else "ok")

    client_net_ms = max(0.0, e2e_ms - server_total_ms) if server_total_ms > 0 else e2e_ms
    server_app_overhead_ms = max(0.0, server_total_ms - server_gemini_ms)

    is_429 = (http_status == 429) or (gemini_status == "rate_limited_429") or ("429" in reply_text)
    is_error = (http_status != 200) or (gemini_status != "ok") or reply_text.startswith("Error communicating")

    return {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "pattern_id": pattern_id,
        "pattern_label": pattern_label,
        "prompt_type": prompt_key,
        "phase": phase,
        "trial": trial_index,
        "http_status": http_status,
        "gemini_status": gemini_status,
        "execution_path": execution_path,
        "cloud_run_region": cloud_run_region,
        "vertex_location": vertex_location,
        "e2e_ms": round(e2e_ms, 2),
        "ttfb_ms": round(ttfb_ms, 2),
        "client_net_ms": round(client_net_ms, 2),
        "server_total_ms": round(server_total_ms, 2),
        "server_gemini_ms": round(server_gemini_ms, 2),
        "server_app_overhead_ms": round(server_app_overhead_ms, 2),
        "tcp_connect_ms": round(tcp_ms, 2),
        "tls_handshake_ms": round(tls_ms, 2),
        "is_error": is_error,
        "is_429": is_429,
        "reply_chars": len(reply_text),
        "reply_preview": reply_text[:80].replace("\n", " "),
        "error_detail": error_detail,
    }


def build_summary_markdown(
    metadata: Dict[str, Any],
    patterns: List[Dict[str, str]],
    net_baselines: Dict[str, Any],
    records: List[Dict[str, Any]],
    osaka_error_probe: Optional[Dict[str, Any]],
) -> str:
    """
    計測結果から記事掲載用の統計サマリー Markdown テーブルおよび考察用データおよびクリーンアップ手順を生成する。

    :param metadata: 実行日時・モデル・試行回数等のメタ情報
    :param patterns: パターン定義リスト
    :param net_baselines: TCP/TLS および /api/health 純粋 RTT の計測結果
    :param records: 全リクエスト計測レコードリスト
    :param osaka_error_probe: 大阪Gemini (`asia-northeast2`) 400エラー検証結果
    :return: Markdown 文字列
    """
    lines: List[str] = []
    lines.append("# 東京 vs 大阪リージョン（Cloud Run × Vertex AI Gemini）レイテンシ実測結果")
    lines.append("")
    lines.append("## 1. 測定環境・条件")
    lines.append(f"- **測定日時**: `{metadata['executed_at_jst']}`")
    lines.append(f"- **クライアント発信元**: 東京ローカルPC (macOS / Keep-Alive HTTP/1.1 接続再利用)")
    lines.append(f"- **GCP プロジェクト**: `{metadata['project_id']}`")
    lines.append(f"- **使用モデル**: `{metadata['model']}` (`temperature=0.0`, `thinking_budget=0` 統一)")
    lines.append(f"- **Cloud Run 構成**: `--min-instances=1`, `--cpu=1`, `--memory=512Mi`, `--no-allow-unauthenticated`")
    lines.append(
        f"- **試行回数**: 各パターン × 各プロンプトにつき **ウォームアップ {metadata['warmup_trials']}回（除外）＋ 本計測 {metadata['measured_trials']}回**（時間帯ブレ排除のため4パターン交互ラウンドロビン実行）"
    )
    lines.append("")

    # セクション2: ネットワーク基礎計測 (TCP/TLS + /api/health)
    lines.append("## 2. クライアント〜Cloud Run 純粋ネットワーク遅延（Gemini 除外ベースライン）")
    lines.append("")
    lines.append("| パターン | Cloud Run リージョン | 新規 TCP Connect p50 (ms) | 新規 TLS Handshake p50 (ms) | コールド接続合計 p50 (ms) | Keep-Alive `/api/health` RTT p50 / p95 (ms) |")
    lines.append("| :--- | :--- | ---: | ---: | ---: | ---: |")
    for p in patterns:
        pid = p["id"]
        nb = net_baselines.get(pid, {})
        tcp_s = nb.get("tls_probe", {}).get("tcp_connect_ms", {})
        tls_s = nb.get("tls_probe", {}).get("tls_handshake_ms", {})
        cold_s = nb.get("tls_probe", {}).get("cold_connect_total_ms", {})
        hlth_s = nb.get("health_probe", {}).get("warm_http_rtt_ms", {})
        lines.append(
            f"| {p['label']} | `{p['cr_region']}` | {tcp_s.get('p50', 0):.2f} | {tls_s.get('p50', 0):.2f} | "
            f"**{cold_s.get('p50', 0):.2f}** | **{hlth_s.get('p50', 0):.2f}** / {hlth_s.get('p95', 0):.2f} |"
        )
    lines.append("")

    # セクション3: プロンプト別の区間別レイテンシ統計サマリー
    for prompt_key in ["short", "medium"]:
        prof = PROMPT_PROFILES[prompt_key]
        lines.append(f"## 3-{1 if prompt_key == 'short' else 2}. 本計測サマリー：{prof['label']} (`max_output_tokens={prof['max_output_tokens']}`)")
        lines.append("")
        lines.append(
            "| パターン | E2E p50 (ms) | E2E p95 (ms) | E2E 平均±SD (ms) | E2E 最小/最大 (ms) | Client↔CR 網 p50 (ms) | CR↔Gemini (`server_gemini_ms`) p50 / p95 (ms) | エラー率 / 429 |"
        )
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |")

        for p in patterns:
            pid = p["id"]
            sub = [
                r for r in records
                if r["pattern_id"] == pid and r["prompt_type"] == prompt_key and r["phase"] == "measured"
            ]
            ok_sub = [r for r in sub if not r["is_error"]]
            err_cnt = sum(1 for r in sub if r["is_error"])
            r429_cnt = sum(1 for r in sub if r["is_429"])
            total_cnt = len(sub)
            err_rate = (err_cnt / total_cnt * 100.0) if total_cnt else 0.0

            e2e_s = summarize_series([r["e2e_ms"] for r in ok_sub])
            net_s = summarize_series([r["client_net_ms"] for r in ok_sub])
            gem_s = summarize_series([r["server_gemini_ms"] for r in ok_sub])

            lines.append(
                f"| {p['label']} | **{e2e_s['p50']:.1f}** | {e2e_s['p95']:.1f} | "
                f"{e2e_s['mean']:.1f} ± {e2e_s['std']:.1f} | {e2e_s['min']:.1f} / {e2e_s['max']:.1f} | "
                f"**{net_s['p50']:.2f}** | **{gem_s['p50']:.1f}** / {gem_s['p95']:.1f} | "
                f"{err_rate:.1f}% ({err_cnt}/{total_cnt}) / 429:{r429_cnt} |"
            )
        lines.append("")

    # セクション4: 大阪 Gemini (asia-northeast2) エラー実証記録
    if osaka_error_probe:
        lines.append("## 4. 番外検証：大阪 Cloud Run (`asia-northeast2`) → 大阪 Vertex AI (`asia-northeast2`) 指定時の挙動")
        lines.append("")
        lines.append(
            f"- **検証結果**: `GOOGLE_CLOUD_LOCATION=asia-northeast2` を指定した場合、"
            f"Vertex AI Gemini パブリッシャーモデルが大阪リージョンに未配備（`models.list() = 0件`）のため、"
            f"`X-Gemini-Status: {osaka_error_probe.get('gemini_status')}` が返却されることを確認。"
        )
        lines.append(f"- **応答メッセージ抜粋**: `{osaka_error_probe.get('reply_preview')}`")
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Cloud Run × Vertex AI リージョン別レイテンシ計測スクリプト")
    parser.add_argument("--config-json", required=True, help="デプロイ済みサービスURL一覧を記述したJSONファイルパス")
    parser.add_argument("--output-dir", default="docs/bench_results", help="結果出力ディレクトリ")
    parser.add_argument("--warmup", type=int, default=3, help="各条件のウォームアップ回数 (デフォルト: 3)")
    parser.add_argument("--trials", type=int, default=20, help="各条件の本計測試行回数 (デフォルト: 20)")
    parser.add_argument("--interval-sec", type=float, default=0.15, help="リクエスト間のスリープ秒数")
    args = parser.parse_args()

    with open(args.config_json, "r", encoding="utf-8") as f:
        bench_cfg = json.load(f)

    os.makedirs(args.output_dir, exist_ok=True)
    token = get_identity_token()

    patterns: List[Dict[str, str]] = bench_cfg["patterns"]
    osaka_error_service: Optional[Dict[str, str]] = bench_cfg.get("osaka_error_service")

    print(f"=== [1/4] TCP/TLS ハンドシェイク & /api/health 純粋ネットワーク計測 ({len(patterns)} サービス) ===")
    net_baselines: Dict[str, Any] = {}
    clients: Dict[str, httpx.Client] = {}

    for p in patterns:
        pid = p["id"]
        url = p["url"]
        clients[pid] = httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0))
        tls_res = measure_tcp_tls_handshake(url, trials=8)
        health_res = measure_health_rtt(clients[pid], url, token, trials=10)
        net_baselines[pid] = {
            "tls_probe": tls_res,
            "health_probe": health_res,
        }
        print(
            f"  {p['label']}: Cold(TCP+TLS) p50={tls_res['cold_connect_total_ms']['p50']:.2f}ms | "
            f"Warm /api/health p50={health_res['warm_http_rtt_ms']['p50']:.2f}ms"
        )

    all_records: List[Dict[str, Any]] = []

    for prompt_key in ["short", "medium"]:
        prof = PROMPT_PROFILES[prompt_key]
        print(f"\n=== [2/4] プロンプト '{prompt_key}' ウォームアップ ({args.warmup} 回 × {len(patterns)} パターン) ===")
        # トークン有効期限対策として各フェーズ前に再取得
        token = get_identity_token()
        for w in range(1, args.warmup + 1):
            for p in patterns:
                rec = send_single_chat_probe(
                    client=clients[p["id"]],
                    base_url=p["url"],
                    token=token,
                    pattern_id=p["id"],
                    pattern_label=p["label"],
                    prompt_key=prompt_key,
                    prompt_cfg=prof,
                    phase="warmup",
                    trial_index=w,
                )
                all_records.append(rec)
                print(
                    f"  [warmup #{w}] {p['id']:10s} | E2E={rec['e2e_ms']:7.1f}ms | "
                    f"Net={rec['client_net_ms']:6.2f}ms | Gemini={rec['server_gemini_ms']:7.1f}ms | "
                    f"path={rec['execution_path']} status={rec['gemini_status']}"
                )
                time.sleep(args.interval_sec)

        print(f"\n=== [3/4] プロンプト '{prompt_key}' 本計測 ({args.trials} 回 × {len(patterns)} パターン・交互実行) ===")
        for t in range(1, args.trials + 1):
            for p in patterns:
                rec = send_single_chat_probe(
                    client=clients[p["id"]],
                    base_url=p["url"],
                    token=token,
                    pattern_id=p["id"],
                    pattern_label=p["label"],
                    prompt_key=prompt_key,
                    prompt_cfg=prof,
                    phase="measured",
                    trial_index=t,
                )
                all_records.append(rec)
                time.sleep(args.interval_sec)
            if t % 5 == 0 or t == args.trials:
                print(f"  completed trial {t}/{args.trials} across all {len(patterns)} patterns")

    # 番外検証: 大阪 Cloud Run -> 大阪 Vertex AI (asia-northeast2) 400 FAILED_PRECONDITION 検証
    osaka_error_probe: Optional[Dict[str, Any]] = None
    if osaka_error_service and osaka_error_service.get("url"):
        print("\n=== [4/4] 大阪 Vertex AI (asia-northeast2) エラー挙動確認 ===")
        with httpx.Client(timeout=30.0) as err_client:
            osaka_error_probe = send_single_chat_probe(
                client=err_client,
                base_url=osaka_error_service["url"],
                token=token,
                pattern_id="P0_os_os_invalid",
                pattern_label=osaka_error_service.get("label", "番外: 大阪CR→大阪Gemini"),
                prompt_key="short",
                prompt_cfg=PROMPT_PROFILES["short"],
                phase="error_verification",
                trial_index=1,
            )
            print(
                f"  Osaka->Osaka result: gemini_status={osaka_error_probe['gemini_status']} | "
                f"reply={osaka_error_probe['reply_preview']}"
            )

    for c in clients.values():
        c.close()

    jst = dt.timezone(dt.timedelta(hours=9))
    metadata = {
        "executed_at_jst": dt.datetime.now(jst).strftime("%Y-%m-%d %H:%M:%S JST"),
        "project_id": bench_cfg.get("project_id", "marine-access-331406"),
        "model": bench_cfg.get("model", "gemini-3.5-flash"),
        "warmup_trials": args.warmup,
        "measured_trials": args.trials,
        "prompts": PROMPT_PROFILES,
    }

    # 1. JSON 生データ保存
    json_path = os.path.join(args.output_dir, "raw_latency_results.json")
    full_payload = {
        "metadata": metadata,
        "patterns": patterns,
        "network_baselines": net_baselines,
        "osaka_error_probe": osaka_error_probe,
        "records": all_records,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(full_payload, f, ensure_ascii=False, indent=2)

    # 2. CSV 生データ保存
    csv_path = os.path.join(args.output_dir, "raw_latency_results.csv")
    if all_records:
        fieldnames = list(all_records[0].keys())
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(all_records)

    # 3. 暫定統計サマリー Markdown 出力
    summary_md = build_summary_markdown(
        metadata=metadata,
        patterns=patterns,
        net_baselines=net_baselines,
        records=all_records,
        osaka_error_probe=osaka_error_probe,
    )
    md_path = os.path.join(args.output_dir, "SUMMARY.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(summary_md)

    print(f"\n✅ 計測完了！出力先:\n  - {json_path}\n  - {csv_path}\n  - {md_path}")


if __name__ == "__main__":
    main()
