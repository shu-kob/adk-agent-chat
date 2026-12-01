#!/usr/bin/env python3
"""
リージョン別レイテンシ実測結果の比較グラフ生成スクリプト (scripts/plot_region_latency.py)

【役割】
- `docs/bench_results/raw_latency_results.json` を読み込み、技術記事掲載向けの高解像度 PNG グラフを生成する。
  1. `region_latency_stacked_bar.png`:
     「クライアント↔Cloud Run ネットワーク区間」と「Cloud Run↔Vertex AI Gemini 処理区間」の積み上げ棒グラフ
     （p50 中央値スケールで区間比率を鮮明に表示し、global 特有の p95 テールスパイクもバッジ表示 ＋ 純粋 `/api/health` RTT 比較付き）
  2. `region_latency_boxplot.png`:
     パターン別の分布（p25–p50–p75 箱ひげ図＋個別試行プロット）をコア分布スケールで鮮明に比較し、
     global エンドポイントの極端な外れ値（>上限）は上部コールアウト矢印で明示する3パネル図
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
from typing import Any, Dict, List

from PIL import Image, ImageDraw, ImageFont


FONT_BOLD_CANDIDATES = [
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]
FONT_REG_CANDIDATES = [
    "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]


def load_font(candidates: List[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """利用可能な日本語フォントを指定サイズでロードする。"""
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def pct(vals: List[float], p: float) -> float:
    """数値リストから線形補間でパーセンタイルを算出する。"""
    if not vals:
        return 0.0
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return s[int(k)]
    return s[f] * (c - k) + s[c] * (k - f)


def nice_ceil(val: float) -> float:
    """グラフY軸上限を見やすいキリの良い数値に切り上げる。"""
    if val <= 0:
        return 10.0
    exp = math.floor(math.log10(val))
    base = 10 ** exp
    ratio = val / base
    for step in [1.2, 1.4, 1.5, 1.8, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0]:
        if ratio <= step:
            return step * base
    return 10.0 * base


SHORT_NAMES = {
    "P1_tk_tk": "① 東京CR\n→ 東京Gemini",
    "P2_os_tk": "② 大阪CR\n→ 東京Gemini",
    "P3_tk_gl": "③ 東京CR\n→ global",
    "P4_os_gl": "④ 大阪CR\n→ global",
}


def render_stacked_bar_chart(data: Dict[str, Any], out_path: str) -> None:
    """
    「ネットワーク区間」と「Gemini処理区間」の積み上げ比較棒グラフ（p50中央値フォーカス＋p95テールバッジ）を描画・保存する。
    """
    W, H = 2200, 1340
    img = Image.new("RGB", (W, H), (248, 250, 252))
    draw = ImageDraw.Draw(img)

    f_title = load_font(FONT_BOLD_CANDIDATES, 40)
    f_sub = load_font(FONT_REG_CANDIDATES, 23)
    f_panel = load_font(FONT_BOLD_CANDIDATES, 27)
    f_axis = load_font(FONT_REG_CANDIDATES, 20)
    f_label = load_font(FONT_BOLD_CANDIDATES, 21)
    f_val = load_font(FONT_BOLD_CANDIDATES, 23)
    f_small = load_font(FONT_REG_CANDIDATES, 19)
    f_badge = load_font(FONT_BOLD_CANDIDATES, 18)

    model_name = data["metadata"]["model"]
    trials = data["metadata"]["measured_trials"]

    draw.text(
        (70, 36),
        "東京 vs 大阪リージョン（Cloud Run × Vertex AI Gemini）区間別レイテンシ積み上げ比較",
        fill=(15, 23, 42),
        font=f_title,
    )
    draw.text(
        (70, 92),
        f"モデル: {model_name} (temperature=0.0, thinking_budget=0) | 東京PC発信 Keep-Alive接続 | 各条件 n={trials}試行の中央値 (p50) 積み上げ内訳",
        fill=(71, 85, 105),
        font=f_sub,
    )

    # 凡例
    legend_y = 142
    c_net = (37, 99, 235)      # Blue
    c_gem = (16, 185, 129)     # Emerald
    c_warn_bg = (255, 241, 242)
    c_warn_fg = (190, 18, 60)
    c_ok_bg = (241, 245, 249)
    c_ok_fg = (51, 65, 85)

    draw.rounded_rectangle((70, legend_y - 6, 1830, legend_y + 42), radius=10, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.rectangle((95, legend_y + 7, 127, legend_y + 29), fill=c_net)
    draw.text((138, legend_y + 5), "Client ↔ Cloud Run ネットワーク区間 (E2E − ServerTotal)", fill=(30, 41, 59), font=f_small)

    draw.rectangle((700, legend_y + 7, 732, legend_y + 29), fill=c_gem)
    draw.text((743, legend_y + 5), "Cloud Run ↔ Vertex AI Gemini 推論区間 (ServerTotal)", fill=(30, 41, 59), font=f_small)

    draw.rounded_rectangle((1300, legend_y + 4, 1472, legend_y + 33), radius=8, fill=c_warn_bg, outline=c_warn_fg, width=1)
    draw.text((1314, legend_y + 6), "p95 > 3,000ms", fill=c_warn_fg, font=f_badge)
    draw.text((1486, legend_y + 5), "global テール遅延スパイク警告", fill=(30, 41, 59), font=f_small)

    patterns = data["patterns"]
    records = [r for r in data["records"] if r["phase"] == "measured" and not r["is_error"]]

    panels = [
        ("short", "A. Short プロンプト（固定2文字応答 / max_tokens=16）", 70, 1065, 1200.0),
        ("medium", "B. Medium プロンプト（日本語約250文字説明 / max_tokens=512）", 1115, 2110, 2500.0),
    ]

    for p_key, p_title, x0, x1, target_ymax in panels:
        y_card0, y_card1 = 205, 975
        draw.rounded_rectangle((x0, y_card0, x1, y_card1), radius=16, fill=(255, 255, 255), outline=(203, 213, 225), width=2)
        draw.text((x0 + 28, y_card0 + 22), p_title, fill=(15, 23, 42), font=f_panel)

        plot_x0 = x0 + 100
        plot_x1 = x1 - 36
        plot_y0 = y_card0 + 115
        plot_y1 = y_card1 - 95

        stats_list = []
        max_stack = 0.0
        for pat in patterns:
            pid = pat["id"]
            sub = [r for r in records if r["pattern_id"] == pid and r["prompt_type"] == p_key]
            net_p50 = pct([r["client_net_ms"] for r in sub], 50.0)
            srv_p50 = pct([r["server_total_ms"] for r in sub], 50.0)
            gem_p50 = pct([r["server_gemini_ms"] for r in sub], 50.0)
            e2e_p50 = pct([r["e2e_ms"] for r in sub], 50.0)
            e2e_p95 = pct([r["e2e_ms"] for r in sub], 95.0)
            max_stack = max(max_stack, net_p50 + srv_p50)
            stats_list.append({
                "pid": pid,
                "net_p50": net_p50,
                "srv_p50": srv_p50,
                "gem_p50": gem_p50,
                "e2e_p50": e2e_p50,
                "e2e_p95": e2e_p95,
            })

        y_max = max(target_ymax, nice_ceil(max_stack * 1.25))

        grid_steps = 6 if y_max == 1200.0 else 5
        for i in range(grid_steps + 1):
            val = y_max * i / float(grid_steps)
            yy = plot_y1 - (val / y_max) * (plot_y1 - plot_y0)
            draw.line([(plot_x0, yy), (plot_x1, yy)], fill=(226, 232, 240) if i > 0 else (100, 116, 139), width=2 if i == 0 else 1)
            lbl = f"{int(round(val))}"
            bbox = draw.textbbox((0, 0), lbl, font=f_axis)
            draw.text((plot_x0 - 12 - (bbox[2] - bbox[0]), yy - 12), lbl, fill=(71, 85, 105), font=f_axis)

        draw.text((x0 + 22, plot_y0 - 34), "(ms)", fill=(71, 85, 105), font=f_axis)

        n_bars = len(stats_list)
        slot_w = (plot_x1 - plot_x0) / n_bars
        bar_w = min(124, slot_w * 0.58)

        for idx, st in enumerate(stats_list):
            bcx = plot_x0 + slot_w * (idx + 0.5)
            bx0 = bcx - bar_w / 2
            bx1 = bcx + bar_w / 2

            h_net = (st["net_p50"] / y_max) * (plot_y1 - plot_y0)
            h_srv = (st["srv_p50"] / y_max) * (plot_y1 - plot_y0)

            y_net_top = plot_y1 - h_net
            y_srv_top = y_net_top - h_srv

            # 下段: Client <-> Cloud Run ネットワーク区間
            draw.rectangle((bx0, y_net_top, bx1, plot_y1), fill=c_net)
            # 上段: Cloud Run <-> Gemini 処理区間
            draw.rectangle((bx0, y_srv_top, bx1, y_net_top), fill=c_gem)

            # Gemini 区間ラベル
            g_txt = f"Gemini\n{st['gem_p50']:.0f}ms"
            for li, gl in enumerate(g_txt.split("\n")):
                gb = draw.textbbox((0, 0), gl, font=f_badge)
                draw.text((bcx - (gb[2] - gb[0]) / 2, y_srv_top + h_srv / 2 - 22 + li * 23), gl, fill=(255, 255, 255), font=f_badge)

            # Network 区間ラベル
            n_txt = f"網 {st['net_p50']:.0f}ms"
            nb = draw.textbbox((0, 0), n_txt, font=f_badge)
            if h_net >= 24:
                draw.text((bcx - (nb[2] - nb[0]) / 2, y_net_top + (h_net - 18) / 2), n_txt, fill=(255, 255, 255), font=f_badge)
            else:
                draw.text((bcx - (nb[2] - nb[0]) / 2, y_net_top - 22), n_txt, fill=(219, 234, 254), font=f_badge)

            # バー上部の E2E p50 + p95 バッジ
            t_p50 = f"p50: {st['e2e_p50']:,.0f}ms"
            b_p50 = draw.textbbox((0, 0), t_p50, font=f_label)
            draw.text((bcx - (b_p50[2] - b_p50[0]) / 2, y_srv_top - 64), t_p50, fill=(15, 23, 42), font=f_label)

            is_spike = st["e2e_p95"] > 3000.0
            p95_str = f"p95: {st['e2e_p95']/1000:.1f}s !" if is_spike else f"p95: {st['e2e_p95']:.0f}ms"
            bp = draw.textbbox((0, 0), p95_str, font=f_badge)
            pw = (bp[2] - bp[0]) + 20
            draw.rounded_rectangle(
                (bcx - pw / 2, y_srv_top - 36, bcx + pw / 2, y_srv_top - 8),
                radius=7,
                fill=c_warn_bg if is_spike else c_ok_bg,
                outline=c_warn_fg if is_spike else (203, 213, 225),
                width=2 if is_spike else 1,
            )
            draw.text((bcx - (bp[2] - bp[0]) / 2, y_srv_top - 33), p95_str, fill=c_warn_fg if is_spike else c_ok_fg, font=f_badge)

            # X軸ラベル
            short_lbl = SHORT_NAMES.get(st["pid"], st["pid"])
            for li, lstr in enumerate(short_lbl.split("\n")):
                lb = draw.textbbox((0, 0), lstr, font=f_label)
                draw.text((bcx - (lb[2] - lb[0]) / 2, plot_y1 + 16 + li * 28), lstr, fill=(30, 41, 59), font=f_label)

    # 下部カード: 純粋インフラ遅延 (/api/health Keep-Alive RTT vs 初回 TCP+TLS)
    by0, by1 = 1005, 1305
    draw.rounded_rectangle((70, by0, 2110, by1), radius=16, fill=(255, 255, 255), outline=(203, 213, 225), width=2)
    draw.text(
        (100, by0 + 20),
        "C. クライアント(東京PC) ↔ Cloud Run 純粋インフラ遅延比較（Gemini推論を除いた /api/health 往復 & TLSハンドシェイク）",
        fill=(15, 23, 42),
        font=f_panel,
    )

    nb_data = data.get("network_baselines", {})
    max_nb = 10.0
    nb_rows = []
    for pat in patterns:
        pid = pat["id"]
        entry = nb_data.get(pid, {})
        cold_p50 = entry.get("tls_probe", {}).get("cold_connect_total_ms", {}).get("p50", 0.0)
        warm_p50 = entry.get("health_probe", {}).get("warm_http_rtt_ms", {}).get("p50", 0.0)
        max_nb = max(max_nb, cold_p50, warm_p50)
        nb_rows.append((SHORT_NAMES.get(pid, pid).replace("\n", " "), warm_p50, cold_p50))

    max_nb = nice_ceil(max_nb * 1.15)
    hx0, hx1 = 440, 1280  # 右側テキスト領域を十分に確保
    for i, (name_str, warm_ms, cold_ms) in enumerate(nb_rows):
        ry = by0 + 78 + i * 50
        draw.text((105, ry + 3), name_str, fill=(30, 41, 59), font=f_axis)
        w_cold = (cold_ms / max_nb) * (hx1 - hx0)
        w_warm = (warm_ms / max_nb) * (hx1 - hx0)
        draw.rounded_rectangle((hx0, ry + 2, hx0 + max(w_cold, 4), ry + 32), radius=6, fill=(191, 219, 254))
        draw.rounded_rectangle((hx0, ry + 7, hx0 + max(w_warm, 4), ry + 27), radius=4, fill=(37, 99, 235))
        draw.text(
            (hx0 + max(w_cold, w_warm) + 22, ry + 4),
            f"Keep-Alive /api/health RTT p50: {warm_ms:.2f} ms   |   初回 TCP+TLS 合計 p50: {cold_ms:.2f} ms",
            fill=(30, 41, 59),
            font=f_small,
        )

    img.save(out_path, format="PNG")


def render_boxplot_chart(data: Dict[str, Any], out_path: str) -> None:
    """
    コア分布（p25–p50–p75）が鮮明に読み取れるスケールに調整した3パネル箱ひげ図＋全試行プロットを描画・保存する。
    上限を超える global テール外れ値はパネル上部に件数・最大値をコールアウト表示する。
    """
    W, H = 2280, 1080
    img = Image.new("RGB", (W, H), (248, 250, 252))
    draw = ImageDraw.Draw(img)

    f_title = load_font(FONT_BOLD_CANDIDATES, 38)
    f_sub = load_font(FONT_REG_CANDIDATES, 22)
    f_panel = load_font(FONT_BOLD_CANDIDATES, 25)
    f_axis = load_font(FONT_REG_CANDIDATES, 20)
    f_label = load_font(FONT_BOLD_CANDIDATES, 20)
    f_small = load_font(FONT_REG_CANDIDATES, 18)
    f_callout = load_font(FONT_BOLD_CANDIDATES, 17)

    model_name = data["metadata"]["model"]
    trials = data["metadata"]["measured_trials"]

    draw.text(
        (60, 34),
        "東京 vs 大阪リージョン レイテンシ分布比較（箱ひげ図 ＋ 全試行プロット）",
        fill=(15, 23, 42),
        font=f_title,
    )
    draw.text(
        (60, 88),
        f"モデル: {model_name} | 箱: 四分位範囲(p25–p75)・太線: 中央値(p50)・ひげ: p5–p95・点: 各試行値 (n={trials}) ※global外れ値は上部に明記",
        fill=(71, 85, 105),
        font=f_sub,
    )

    patterns = data["patterns"]
    records = [r for r in data["records"] if r["phase"] == "measured" and not r["is_error"]]

    palette = [
        ((219, 234, 254), (29, 78, 216)),   # P1: Blue
        ((254, 226, 226), (185, 28, 28)),   # P2: Crimson
        ((209, 250, 229), (4, 120, 87)),    # P3: Emerald
        ((254, 243, 199), (180, 83, 9)),    # P4: Amber
    ]

    # コア分布が見やすい明示的Y軸上限 (ms)
    panel_specs = [
        ("net_all", "1. Client ↔ Cloud Run 網遅延\n   (E2E − ServerTotal, 全試行 n=40)", 60, 760, 260.0),
        ("short_e2e", "2. Short プロンプト E2E 合計\n   (max_output_tokens=16, n=20)", 800, 1500, 1500.0),
        ("medium_e2e", "3. Medium プロンプト E2E 合計\n   (日本語約250文字説明, n=20)", 1540, 2240, 2600.0),
    ]

    rng = random.Random(42)

    for mode, title_str, x0, x1, y_cap in panel_specs:
        yc0, yc1 = 150, 1030
        draw.rounded_rectangle((x0, yc0, x1, yc1), radius=16, fill=(255, 255, 255), outline=(203, 213, 225), width=2)
        for li, ltxt in enumerate(title_str.split("\n")):
            draw.text((x0 + 24, yc0 + 20 + li * 30), ltxt, fill=(15, 23, 42), font=f_panel if li == 0 else f_small)

        px0, px1 = x0 + 92, x1 - 28
        py0, py1 = yc0 + 135, yc1 - 105
        y_max = y_cap

        series_by_pat: List[List[float]] = []
        for pat in patterns:
            pid = pat["id"]
            if mode == "net_all":
                vals = [r["client_net_ms"] for r in records if r["pattern_id"] == pid]
            elif mode == "short_e2e":
                vals = [r["e2e_ms"] for r in records if r["pattern_id"] == pid and r["prompt_type"] == "short"]
            else:
                vals = [r["e2e_ms"] for r in records if r["pattern_id"] == pid and r["prompt_type"] == "medium"]
            series_by_pat.append(vals)

        for i in range(6):
            val = y_max * i / 5.0
            yy = py1 - (val / y_max) * (py1 - py0)
            draw.line([(px0, yy), (px1, yy)], fill=(226, 232, 240) if i > 0 else (100, 116, 139), width=2 if i == 0 else 1)
            lbl = f"{int(round(val))}"
            bb = draw.textbbox((0, 0), lbl, font=f_axis)
            draw.text((px0 - 10 - (bb[2] - bb[0]), yy - 11), lbl, fill=(71, 85, 105), font=f_axis)

        draw.text((x0 + 18, py0 - 34), "(ms)", fill=(71, 85, 105), font=f_small)

        slot_w = (px1 - px0) / len(patterns)
        box_w = min(78, slot_w * 0.54)

        for idx, (pat, vals) in enumerate(zip(patterns, series_by_pat)):
            if not vals:
                continue
            fill_c, stroke_c = palette[idx % len(palette)]
            bcx = px0 + slot_w * (idx + 0.5)

            p05 = pct(vals, 5.0)
            p25 = pct(vals, 25.0)
            p50 = pct(vals, 50.0)
            p75 = pct(vals, 75.0)
            p95 = pct(vals, 95.0)
            outliers_above = [v for v in vals if v > y_max]

            def to_y_clamped(v: float) -> float:
                vc = max(0.0, min(v, y_max))
                return py1 - (vc / y_max) * (py1 - py0)

            y05 = to_y_clamped(p05)
            y25 = to_y_clamped(p25)
            y50 = to_y_clamped(p50)
            y75 = to_y_clamped(p75)
            y95 = to_y_clamped(p95)

            # ひげ描画 (上限を超える場合は破線風＋上向き矢印)
            draw.line([(bcx, y95), (bcx, y75)], fill=stroke_c, width=3)
            draw.line([(bcx, y25), (bcx, y05)], fill=stroke_c, width=3)
            if p95 <= y_max:
                draw.line([(bcx - box_w * 0.28, y95), (bcx + box_w * 0.28, y95)], fill=stroke_c, width=3)
            else:
                # 上向き矢印
                draw.polygon([(bcx, py0 - 8), (bcx - 8, py0 + 6), (bcx + 8, py0 + 6)], fill=(190, 18, 60))

            draw.line([(bcx - box_w * 0.28, y05), (bcx + box_w * 0.28, y05)], fill=stroke_c, width=3)

            # 箱 (p25 - p75)
            draw.rectangle((bcx - box_w / 2, min(y75, y25 - 4), bcx + box_w / 2, y25), fill=fill_c, outline=stroke_c, width=3)
            # 中央値 (p50)
            draw.line([(bcx - box_w / 2, y50), (bcx + box_w / 2, y50)], fill=stroke_c, width=5)

            # 表示範囲内の個別データ点プロット
            for v in vals:
                if v <= y_max:
                    jx = bcx + rng.uniform(-box_w * 0.28, box_w * 0.28)
                    jy = to_y_clamped(v)
                    draw.ellipse((jx - 4, jy - 4, jx + 4, jy + 4), fill=stroke_c)

            # p50 ラベル（箱の横または下側見やすい位置）
            m_txt = f"p50:{p50:.0f}ms"
            mb = draw.textbbox((0, 0), m_txt, font=f_callout)
            lbl_y = max(py0 + 14, min(y75, to_y_clamped(max([v for v in vals if v <= y_max] or [p75]))) - 28)
            if outliers_above:
                # 上部に外れ値コールアウトを表示
                out_txt = f"▲外れ値{len(outliers_above)}件\n最大{max(outliers_above)/1000:.1f}s"
                for oli, ol_line in enumerate(out_txt.split("\n")):
                    ob = draw.textbbox((0, 0), ol_line, font=f_callout)
                    draw.text((bcx - (ob[2] - ob[0]) / 2, py0 - 48 + oli * 20), ol_line, fill=(190, 18, 60), font=f_callout)
                # p50 は箱の下（ひげ下）に表示
                draw.text((bcx - (mb[2] - mb[0]) / 2, min(py1 - 24, y05 + 8)), m_txt, fill=stroke_c, font=f_callout)
            else:
                draw.text((bcx - (mb[2] - mb[0]) / 2, lbl_y), m_txt, fill=stroke_c, font=f_callout)

            short_lbl = SHORT_NAMES.get(pat["id"], pat["id"])
            for li, lstr in enumerate(short_lbl.split("\n")):
                lb = draw.textbbox((0, 0), lstr, font=f_label)
                draw.text((bcx - (lb[2] - lb[0]) / 2, py1 + 18 + li * 26), lstr, fill=(30, 41, 59), font=f_label)

    img.save(out_path, format="PNG")


def main() -> None:
    parser = argparse.ArgumentParser(description="リージョン別レイテンシ比較グラフ生成スクリプト")
    parser.add_argument("--input-json", default="docs/bench_results/raw_latency_results.json", help="入力 JSON パス")
    parser.add_argument("--output-dir", default="docs/bench_results", help="PNG 保存ディレクトリ")
    args = parser.parse_args()

    with open(args.input_json, "r", encoding="utf-8") as f:
        data = json.load(f)

    os.makedirs(args.output_dir, exist_ok=True)
    bar_path = os.path.join(args.output_dir, "region_latency_stacked_bar.png")
    box_path = os.path.join(args.output_dir, "region_latency_boxplot.png")

    render_stacked_bar_chart(data, bar_path)
    render_boxplot_chart(data, box_path)
    print(f"✅ グラフ再出力完了:\n  - {bar_path}\n  - {box_path}")


if __name__ == "__main__":
    main()
