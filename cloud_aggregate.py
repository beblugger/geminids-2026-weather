#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026 双子座流星雨 · 多模式逐小时云量追踪（GitHub Actions 自动更新版）

抓取 Open-Meteo 8 个确定性模式 + 4 个集合预报模式，计算加权共识、观星适宜度与晴空概率，
输出：
  - docs/sites/cloud_<key>.png   单地高分辨率卡片（适合手机/公众号直接使用）
  - docs/cloud_all.png           5 地横向总览图
  - docs/meta.json               结构化元数据与刷新时间
  - docs/index.html              移动端友好的实时追踪网页（GitHub Pages）

用法：
  python3 cloud_aggregate.py
  python3 cloud_aggregate.py --out docs
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

TZ_BJT = ZoneInfo("Asia/Shanghai")

SITES = [
    dict(
        key="yld",
        name="野鹿荡",
        title="主选 · 东台黄海森林公园",
        alias="盐城 · 黄海滩涂",
        lat=32.875,
        lon=120.875,
        metar="ZSYN",
        night="2026-12-12",
        badge=None,
    ),
    dict(
        key="dongtan",
        name="东滩",
        title="备选 01 · 崇明东滩",
        alias="崇明东滩 · 长江口",
        lat=31.49,
        lon=121.05,
        metar="ZSPD",
        night="2026-12-12",
        badge=None,
    ),
    dict(
        key="qdh",
        name="千岛湖",
        title="备选 02 · 千岛湖",
        alias="淳安 · 湖谷",
        lat=29.5139,
        lon=118.7708,
        metar="ZSHC",
        night="2026-12-12",
        badge=None,
    ),
    dict(
        key="shexian",
        name="歙县",
        title="备选 03 · 安徽歙县",
        alias="黄山 · 徽州古城",
        lat=29.867,
        lon=118.437,
        metar="ZSTX",
        night="2026-12-12",
        badge=None,
    ),
    dict(
        key="minhang",
        name="闵行校区",
        title="校内加场参考 · 极大夜",
        alias="上海交大 · SJTU 闵行",
        lat=31.0249,
        lon=121.4424,
        metar="ZSSS",
        night="2026-12-14",
        badge="极大夜",
    ),
]

DET_MODELS = [
    ("ecmwf_ifs025", "ECMWF IFS", "ECMWF", 1.00),
    ("gfs_seamless", "GFS", "NOAA", 0.90),
    ("icon_seamless", "ICON", "DWD", 0.90),
    ("ukmo_seamless", "UM", "UKMO", 0.85),
    ("meteofrance_seamless", "ARPEGE", "Météo-FR", 0.85),
    ("jma_seamless", "GSM", "JMA", 0.80),
    ("cma_grapes_global", "GRAPES", "CMA", 0.85),
    ("gem_seamless", "GEM", "ECCC", 0.75),
]

ENS_MODELS = [
    ("ecmwf_ifs025", "EC-ENS", "ECMWF", 51),
    ("ncep_gefs025", "GEFS", "NOAA", 31),
    ("icon_global", "ICON-EPS", "DWD", 40),
    ("gem_global", "GEM-ENS", "ECCC", 21),
]

NIGHT_START_HOUR = 18
NIGHT_HOURS = 12
DECAY_DAYS = 6.0

# 配色（与精雕版深蓝星图风格统一）
C_BG_TOP = "#0d1524"
C_BG_BOT = "#070a12"
C_PANEL = "#101827"
C_PANEL_EDGE = "#1e2942"
C_RULE = "#1b2437"
C_TXT = "#eaeef7"
C_TXT_DIM = "#909ab1"
C_TXT_FAINT = "#5d6882"
C_ACCENT = "#7fb2ff"
C_GOLD = "#e6a74f"
C_GOLD_LINE = "#b58542"
C_BADGE = "#cf7958"
C_WARN = "#e8b04b"
C_GOOD = "#5fd6a8"
C_MISS = "#141c2e"
C_MISS_HATCH = "#25304a"

CLOUD_STOPS = [
    (0.00, "#0d2346"),
    (0.30, "#245386"),
    (0.55, "#4c7ba8"),
    (0.80, "#9ab2cb"),
    (0.92, "#cfd7e0"),
    (1.00, "#efe8d8"),
]


def fetch_json(url: str, timeout: int = 25, tries: int = 3):
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "geminids2026-weather-bot/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8")), None
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
    return None, last


class Source:
    def __init__(self, key, label, org, kind, n=None):
        self.key, self.label, self.org = key, label, org
        self.kind = kind
        self.n = n
        self.total, self.low, self.mid, self.high = {}, {}, {}, {}
        self.members = {}
        self.last_valid = None
        self.error = None

    @property
    def active(self):
        return bool(self.total)

    @property
    def reason(self):
        if self.last_valid:
            return f'时效仅到 {self.last_valid[5:10].replace("-", "/")} {self.last_valid[11:16]}'
        return self.error or "无数据"


def night_slots(date_str: str) -> list[str]:
    d = dt.date.fromisoformat(date_str)
    out = []
    for i in range(NIGHT_HOURS):
        h = NIGHT_START_HOUR + i
        out.append(f"{(d + dt.timedelta(days=h // 24)).isoformat()}T{h % 24:02d}:00")
    return out


def _col_belongs(col: str, key: str) -> bool:
    if col == "time":
        return False
    return (
        col.endswith("_" + key)
        or col.endswith("_" + key + "_ensemble")
        or col.endswith("_" + key + "_eps")
    )


def pull(site: dict, slots: list[str]):
    det = {k: Source(k, lab, org, "det") for k, lab, org, _ in DET_MODELS}
    ens = {k: Source(k, lab, org, "ens", n) for k, lab, org, n in ENS_MODELS}
    meta = {"endpoints": {}, "errors": []}

    q = dict(
        latitude=site["lat"],
        longitude=site["lon"],
        hourly="cloud_cover,cloud_cover_low,cloud_cover_mid,cloud_cover_high",
        models=",".join(k for k, *_ in DET_MODELS),
        forecast_days=16,
        timezone="Asia/Shanghai",
    )
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q)
    data, err = fetch_json(url)
    meta["endpoints"]["det"] = url
    if err:
        meta["errors"].append(f"det: {err}")
    else:
        h = data["hourly"]
        idx = {t: i for i, t in enumerate(h["time"])}
        for k, src in det.items():
            cols = {
                v: h.get(f"{v}_{k}")
                for v in ("cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high")
            }
            if not cols["cloud_cover"]:
                src.error = "接口未返回"
                continue
            for var, bucket in (
                ("cloud_cover", src.total),
                ("cloud_cover_low", src.low),
                ("cloud_cover_mid", src.mid),
                ("cloud_cover_high", src.high),
            ):
                col = cols[var]
                if col is None:
                    continue
                for slot in slots:
                    i = idx.get(slot)
                    if i is not None and col[i] is not None:
                        bucket[slot] = float(col[i])
            valid = [t for t, v in zip(h["time"], cols["cloud_cover"]) if v is not None]
            src.last_valid = valid[-1] if valid else None
            if not src.total:
                src.error = "目标夜已超出时效"

    q = dict(
        latitude=site["lat"],
        longitude=site["lon"],
        hourly="cloud_cover",
        models=",".join(k for k, *_ in ENS_MODELS),
        forecast_days=16,
        timezone="Asia/Shanghai",
    )
    url = "https://ensemble-api.open-meteo.com/v1/ensemble?" + urllib.parse.urlencode(q)
    data, err = fetch_json(url)
    meta["endpoints"]["ens"] = url
    if err:
        meta["errors"].append(f"ens: {err}")
    else:
        h = data["hourly"]
        idx = {t: i for i, t in enumerate(h["time"])}
        for k, src in ens.items():
            cols = [c for c in h if c != "time" and _col_belongs(c, k)]
            if not cols:
                src.error = "接口未返回"
                continue
            src.n = len(cols)
            for slot in slots:
                i = idx.get(slot)
                if i is None:
                    continue
                vals = [h[c][i] for c in cols if h[c][i] is not None]
                if len(vals) >= max(3, len(cols) // 3):
                    src.members[slot] = [float(v) for v in vals]
                    src.total[slot] = sum(vals) / len(vals)
            valid = [t for t, v in zip(h["time"], h[cols[0]]) if v is not None]
            src.last_valid = valid[-1] if valid else None
            if not src.members:
                src.error = "目标夜已超出时效"

    return list(det.values()) + list(ens.values()), meta


def weighted_median(pairs):
    pairs = sorted(pairs)
    tot = sum(w for _, w in pairs)
    if tot <= 0:
        return None
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= tot / 2:
            return v
    return pairs[-1][0]


def star_score(total, low, high):
    lv = low if low is not None else total
    hv = high if high is not None else total * 0.5
    return 100 * (0.55 * (1 - total / 100) + 0.25 * (1 - lv / 100) + 0.20 * (1 - hv / 100))


def p_below(src, slot, thr):
    m = src.members.get(slot)
    if not m:
        return None
    return 100.0 * sum(1 for v in m if v < thr) / len(m)


def best_window(slots, scores, width=3):
    best, best_val = None, -1
    for i in range(len(slots) - width + 1):
        chunk = [scores.get(s) for s in slots[i : i + width]]
        if any(c is None for c in chunk):
            continue
        v = sum(chunk) / width
        if v > best_val:
            best, best_val = (slots[i], slots[i + width - 1]), v
    return best, best_val


def hhmm(slot: str) -> str:
    return slot[11:16]


def setup_mpl():
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager as fm

    # 优先加载系统 Noto Sans CJK / 本地字体
    candidate_dirs = [
        Path(__file__).resolve().parent / "fonts",
        Path("/usr/share/fonts/opentype/noto"),
        Path("/usr/share/fonts/truetype/noto"),
        Path("/usr/share/fonts/google-noto-cjk"),
        Path("/home/windy/astro/双子座2026/assets/fonts"),
    ]
    for d in candidate_dirs:
        if d.exists():
            for ext in ("*.otf", "*.ttc", "*.ttf"):
                for f in sorted(d.glob(ext)):
                    try:
                        fm.fontManager.addfont(str(f))
                    except Exception:  # noqa: BLE001
                        pass

    avail = {f.name for f in fm.fontManager.ttflist}
    chosen = "DejaVu Sans"
    for name in ("Noto Sans SC", "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei"):
        if name in avail:
            chosen = name
            break

    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.family": chosen,
        "axes.unicode_minus": False,
        "figure.facecolor": C_BG_BOT,
        "savefig.facecolor": C_BG_BOT,
        "text.color": C_TXT,
    })
    return plt


def cloud_cmap():
    from matplotlib.colors import LinearSegmentedColormap
    return LinearSegmentedColormap.from_list("cloud", CLOUD_STOPS, N=256)


def draw_panel(ax, site: dict, v: dict, slots: list[str], t_now: dt.datetime | None = None):
    from matplotlib.colors import to_rgb
    from matplotlib.patches import FancyBboxPatch, Rectangle

    ax.set_axis_off()
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.add_patch(FancyBboxPatch(
        (0.012, 0.012), 0.976, 0.976,
        boxstyle="round,pad=0,rounding_size=0.022",
        facecolor=C_PANEL, edgecolor=C_PANEL_EDGE,
        linewidth=1.1, transform=ax.transAxes, zorder=0,
    ))

    # ---------- 抬头 ----------
    ax.text(0.052, 0.968, site["name"], fontsize=26, fontweight="bold",
            color=C_TXT, va="top", ha="left")
    ax.text(0.052, 0.902, f'{site["alias"]}　·　{abs(site["lat"]):.3f}°N {abs(site["lon"]):.3f}°E',
            fontsize=9.2, color=C_TXT_FAINT, va="top", ha="left")

    med, pb = v["median_cloud"], v["p_clear"]
    for x, val, lab, col in (
        (0.948, med, "中位云量", C_TXT),
        (0.786, pb, "P(云 < 30%)", C_GOLD),
    ):
        if val is None:
            ax.text(x, 0.950, "—", fontsize=16, color=C_TXT_FAINT, ha="right", va="center")
        else:
            ax.text(x, 0.970, f"{val:.0f}%", fontsize=20, fontweight="bold",
                    color=col, ha="right", va="top")
        ax.text(x, 0.910, lab, fontsize=8.4, color=C_TXT_FAINT, ha="right", va="top")
    ax.plot([0.838, 0.838], [0.902, 0.960], color=C_RULE, linewidth=1.1)

    # ---------- 徽标 + 时间表头 ----------
    ax.plot([0.052, 0.948], [0.864, 0.864], color=C_RULE, linewidth=1.0)
    if site.get("badge"):
        ax.add_patch(FancyBboxPatch(
            (0.052, 0.838), 0.095, 0.025,
            boxstyle="round,pad=0,rounding_size=0.009",
            facecolor=C_BADGE, edgecolor="none", zorder=2,
        ))
        ax.text(0.052 + 0.0475, 0.8505, site["badge"], fontsize=7.8, fontweight="bold",
                color="#fff6ee", ha="center", va="center", zorder=3)

    gx0, gx1 = 0.264, 0.948
    rows = v["rows"]
    rh = 0.039
    gy1 = 0.824
    gy0 = gy1 - rh * len(rows)
    cw = (gx1 - gx0) / len(slots)
    cmap = cloud_cmap()

    ax.text(gx0 - 0.012, 0.850, "BJT", fontsize=7.5, color=C_TXT_FAINT, ha="right", va="top")
    midnight_x = None
    for j, slot in enumerate(slots):
        h = int(slot[11:13])
        if h == 0:
            midnight_x = gx0 + cw * j
        night = h >= 19 or h <= 4
        ax.text(gx0 + cw * (j + 0.5), 0.850, f"{h:02d}", fontsize=10.2,
                color=C_TXT if night else C_TXT_FAINT, ha="center", va="top",
                fontweight="bold" if night else "normal")

    for i, row in enumerate(rows):
        y = gy1 - rh * (i + 1)
        is_cons = row["kind"] == "cons"
        if is_cons:
            ax.plot([0.052, 0.948], [y + rh + 0.005] * 2, color=C_GOLD_LINE,
                    linewidth=0.95, alpha=0.85)

        label = row["label"] + (f' {row["n"]}' if row.get("n") and row["active"] else "")
        ax.text(0.242, y + rh / 2, label, fontsize=9.3,
                color=(C_GOLD if is_cons else C_TXT if row["active"] else C_TXT_FAINT),
                ha="right", va="center", fontweight="bold" if is_cons else "normal")

        if not row["active"]:
            ax.add_patch(Rectangle((gx0, y), gx1 - gx0, rh, facecolor=C_MISS,
                                   edgecolor="none", zorder=1))
            ax.add_patch(Rectangle((gx0, y), gx1 - gx0, rh, facecolor="none",
                                   edgecolor=C_MISS_HATCH, linewidth=0, hatch="///",
                                   alpha=0.9, zorder=1))
            ax.text(gx0 + (gx1 - gx0) / 2, y + rh / 2, row["reason"], fontsize=7.2,
                    color=C_TXT_FAINT, ha="center", va="center", style="italic")
            continue

        for j, slot in enumerate(slots):
            x = gx0 + cw * j
            val = row["values"].get(slot)
            if val is None:
                ax.add_patch(Rectangle((x, y), cw, rh, facecolor=C_MISS,
                                       edgecolor="none", zorder=1))
                continue
            col = cmap(min(1.0, max(0.0, val / 100.0)))
            ax.add_patch(Rectangle((x, y), cw, rh, facecolor=col,
                                   edgecolor=C_PANEL, linewidth=0.65, zorder=1))
            lum = sum(to_rgb(col)) / 3
            ax.text(x + cw / 2, y + rh / 2, f"{val:.0f}",
                    fontsize=8.0 if is_cons else 7.2,
                    color="#0b1020" if lum > 0.58 else "#e5ecfa",
                    ha="center", va="center", zorder=3,
                    fontweight="bold" if is_cons else "normal",
                    alpha=1.0 if is_cons else 0.94)

    if any(r["active"] for r in rows if r["kind"] == "cons"):
        ax.add_patch(Rectangle((gx0 - 0.004, gy0), gx1 - gx0 + 0.008, rh,
                               facecolor="none", edgecolor=C_GOLD_LINE, linewidth=1.25,
                               alpha=0.92, zorder=4))

    # 午夜 00:00 虚线
    if midnight_x is not None:
        ax.plot([midnight_x, midnight_x], [gy0 - 0.014, gy1 + 0.006],
                color=C_ACCENT, linewidth=0.9, linestyle=(0, (3, 3)), alpha=0.55, zorder=5)

    # ---------- 适宜度 ----------
    sy1 = gy0 - 0.020
    sy0 = sy1 - 0.082
    sc = [v["scores"].get(s) for s in slots]
    sc_any = any(x is not None for x in sc)
    xs = [gx0 + cw * (j + 0.5) for j in range(len(slots))]
    ax.text(0.242, sy1 - 0.004, "适宜度", fontsize=8.4, color=C_TXT_DIM, ha="right", va="center")
    ax.plot([gx0 - 0.004, gx1 + 0.004], [sy1, sy1], color=C_RULE, linewidth=0.8)

    if not sc_any:
        ax.text(gx0 + (gx1 - gx0) / 2, (sy0 + sy1) / 2, "无共识，不计算适宜度",
                fontsize=7.8, color=C_TXT_FAINT, ha="center", va="center", style="italic")
    else:
        yy = sy0 + (sy1 - sy0) * 0.70
        ax.plot([gx0, gx1], [yy, yy], color="#33405e", linewidth=0.75,
                linestyle=(0, (3, 3)), zorder=1)
        ax.text(gx1 - 0.002, yy + 0.005, "70", fontsize=6.4, color=C_TXT_FAINT,
                ha="right", va="bottom")

    pts = [(x, sy0 + (sy1 - sy0) * (s / 100.0)) for x, s in zip(xs, sc) if s is not None]
    if len(pts) >= 2:
        pxs, pys = zip(*pts)
        ax.fill_between(pxs, sy0, pys, color=C_ACCENT, alpha=0.14, linewidth=0)
        ax.plot(pxs, pys, color=C_ACCENT, linewidth=1.9, solid_capstyle="round", zorder=4)
        for (x, y), s in zip(pts, [s for s in sc if s is not None]):
            ok = s >= 70
            ax.scatter([x], [y], s=26 if ok else 12, color=C_GOOD if ok else C_GOLD,
                       edgecolor=C_PANEL if ok else "none", linewidth=1.0, zorder=5)

    # ---------- 结论 ----------
    ry = sy0 - 0.036
    ax.plot([0.052, 0.948], [ry, ry], color=C_RULE, linewidth=1.0)
    ax.text(0.052, ry - 0.022, v["headline"], fontsize=11.0, color=C_TXT,
            va="top", ha="left", fontweight="bold")
    ax.text(0.052, ry - 0.062, v["detail"], fontsize=8.8, color=C_TXT_DIM,
            va="top", ha="left", linespacing=1.6)
    if v.get("note"):
        ax.text(0.052, max(ry - 0.122, 0.092), v["note"], fontsize=8.2, color=C_WARN,
                va="top", ha="left")

    ax.plot([0.052, 0.948], [0.062, 0.062], color=C_RULE, linewidth=0.8)
    footer_left = f'当晚实况复核：{site["metar"]} 逐 30 分钟 METAR　·　卫星看云团移动'
    ax.text(0.052, 0.037, footer_left, fontsize=8.0, color=C_TXT_FAINT, va="center", ha="left")
    if t_now is not None:
        ax.text(0.948, 0.037, f'更新 {t_now.strftime("%m/%d %H:%M")} BJT',
                fontsize=7.6, color=C_TXT_FAINT, va="center", ha="right")


def render_single(site: dict, v: dict, slots: list[str], out_png: Path, t_now: dt.datetime):
    plt = setup_mpl()
    fig = plt.figure(figsize=(6.4, 7.2), dpi=200)
    ax = fig.add_axes([0, 0, 1, 1])
    draw_panel(ax, site, v, slots, t_now=t_now)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=200, facecolor=C_BG_BOT)
    plt.close(fig)
    return out_png


def render_overview(results, out_png: Path, t_now: dt.datetime, T_days: int):
    plt = setup_mpl()
    import matplotlib.gridspec as gridspec
    import numpy as np
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import LinearSegmentedColormap, Normalize
    from matplotlib.patches import Rectangle

    n = len(results)
    fig = plt.figure(figsize=(5.5 * n, 9.6), dpi=180)
    bg = fig.add_axes([0, 0, 1, 1], zorder=-10)
    bg.set_axis_off()
    g = np.linspace(0, 1, 256).reshape(-1, 1)
    bg.imshow(g, aspect="auto", cmap=LinearSegmentedColormap.from_list("bg", [C_BG_TOP, C_BG_BOT]),
              extent=[0, 1, 0, 1], origin="upper", interpolation="bicubic")

    gs = gridspec.GridSpec(1, n, figure=fig, left=0.008, right=0.992,
                           top=0.775, bottom=0.105, wspace=0.04)

    fig.text(0.015, 0.958, "2026 双子座流星雨 · 5 候选地点自动追踪", fontsize=13.5,
             color=C_TXT_DIM, va="top", ha="left")
    fig.text(0.014, 0.905, "观测夜多模式云量整合", fontsize=34, fontweight="bold",
             color=C_TXT, va="top", ha="left")
    fig.text(0.015, 0.822, "12/12 18:00→12/13 06:00 BJT（闵行校区为 12/14–12/15 极大夜） · 8 确定性模式 + 4 集合预报",
             fontsize=11.0, color=C_TXT_FAINT, va="top", ha="left")

    fig.text(0.985, 0.952, f'自动刷新 {t_now.strftime("%Y-%m-%d %H:%M")} BJT',
             fontsize=10.5, color=C_TXT_DIM, ha="right", va="top")
    t_label = f"T-{T_days}d" if T_days > 0 else ("T-0d" if T_days == 0 else f"T+{-T_days}d")
    conf = "低" if T_days > 10 else ("中" if T_days > 6 else "较高")
    conf_col = C_WARN if T_days > 10 else C_GOOD
    fig.text(0.985, 0.916, t_label, fontsize=17, fontweight="bold",
             color=C_TXT, ha="right", va="top")
    fig.text(0.985, 0.878, f"预报信心 {conf}", fontsize=10.0, color=conf_col,
             ha="right", va="top", fontweight="bold")

    for k, (site, v, slots) in enumerate(results):
        ax = fig.add_subplot(gs[0, k])
        draw_panel(ax, site, v, slots)

    cax = fig.add_axes([0.015, 0.045, 0.13, 0.014])
    sm = ScalarMappable(cmap=cloud_cmap(), norm=Normalize(0, 100))
    cb = fig.colorbar(sm, cax=cax, orientation="horizontal")
    cb.set_ticks([0, 25, 50, 75, 100])
    cb.ax.tick_params(labelsize=7.2, colors=C_TXT_FAINT, length=0, pad=2)
    cb.outline.set_visible(False)
    fig.text(0.015, 0.068, "总云量 %　越浅 = 云越多", fontsize=8.6, color=C_TXT_DIM,
             ha="left", va="bottom")

    lax = fig.add_axes([0.165, 0.040, 0.018, 0.024])
    lax.set_axis_off()
    lax.add_patch(Rectangle((0, 0), 1, 1, facecolor=C_MISS, edgecolor=C_MISS_HATCH,
                            hatch="////", linewidth=0))
    fig.text(0.188, 0.052, "该源时效未覆盖目标夜（斜线 ≠ 无云）", fontsize=8.6,
             color=C_TXT_FAINT, ha="left", va="center")
    fig.text(0.165, 0.018, "适宜度 = 0.55·(1−总云) + 0.25·(1−低云) + 0.20·(1−高云)，"
                           "虚线为 70 阈值；集合概率 = 成员中云量 < 30% 的比例",
             fontsize=8.2, color=C_TXT_FAINT, ha="left", va="center")

    fig.text(0.985, 0.052, "源：ECMWF · NOAA/NCEP · DWD · UKMO · Météo-France · JMA · CMA · ECCC（经 Open-Meteo）",
             fontsize=8.2, color=C_TXT_FAINT, ha="right", va="center")
    fig.text(0.985, 0.022, "模式预报非实况：出行前请用 METAR / 风云四号 / 葵花九号复核",
             fontsize=8.2, color=C_TXT_FAINT, ha="right", va="center")

    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=180, facecolor=C_BG_BOT)
    plt.close(fig)
    return out_png


def write_dashboard(results, out_dir: Path, t_now: dt.datetime, T_days: int):
    t_str = t_now.strftime("%m/%d %H:%M BJT")
    t_badge = f"T-{T_days}d" if T_days > 0 else ("T-0d" if T_days == 0 else f"T+{-T_days}d")
    bust = t_now.strftime("%Y%m%d%H%M")

    tpl_path = Path(__file__).resolve().parent / "template.html"
    if tpl_path.exists():
        html = (
            tpl_path.read_text(encoding="utf-8")
            .replace("{{UPDATED_AT}}", t_str)
            .replace("{{T_BADGE}}", t_badge)
            .replace("{{CACHE_BUST}}", bust)
        )
        (out_dir / "index.html").write_text(html, encoding="utf-8")
        return

    t_str_full = t_now.strftime("%Y-%m-%d %H:%M BJT")

    cards_html = []
    nav_html = []
    for site, v, slots in results:
        night_end = (dt.date.fromisoformat(site["night"]) + dt.timedelta(days=1)).isoformat()
        win_txt = f'{site["night"][5:].replace("-", "/")} 18:00 → {night_end[5:].replace("-", "/")} 06:00'
        med = "—" if v["median_cloud"] is None else f'{v["median_cloud"]:.0f}%'
        pc = "—" if v["p_clear"] is None else f'{v["p_clear"]:.0f}%'
        nav_html.append(f'<a class="pill" href="#{site["key"]}">{site["name"]} · {med}</a>')
        cards_html.append(f"""
        <article class="card" id="{site["key"]}">
          <div class="card-head">
            <div>
              <h2>{site["title"]}</h2>
              <p class="sub">{win_txt} · {v["headline"]}</p>
            </div>
            <div class="stat">
              <span class="k">中位云量</span><strong>{med}</strong>
              <span class="k">P(&lt;30%)</span><strong class="gold">{pc}</strong>
            </div>
          </div>
          <a href="sites/cloud_{site["key"]}.png?v={bust}" target="_blank" rel="noopener">
            <img src="sites/cloud_{site["key"]}.png?v={bust}" alt="{site["title"]} 逐小时云量预报" loading="lazy">
          </a>
        </article>""")

    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>2026 双子座流星雨 · 观测夜云量实时追踪</title>
  <style>
    :root {{
      --bg: #070b14;
      --panel: #101827;
      --border: #223250;
      --text: #eaeef7;
      --dim: #94a1ba;
      --gold: #f0be70;
      --accent: #7fb2ff;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: radial-gradient(circle at top, #121d33 0%, var(--bg) 55%);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Noto Sans SC", "Microsoft YaHei", sans-serif;
      line-height: 1.5;
    }}
    .wrap {{ max-width: 960px; margin: 0 auto; padding: 24px 16px 56px; }}
    header {{
      border: 1px solid var(--border);
      background: rgba(16, 24, 39, 0.88);
      border-radius: 14px;
      padding: 20px 18px;
      margin-bottom: 18px;
    }}
    .eyebrow {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 12px;
      letter-spacing: 1.4px;
      color: var(--gold);
      margin: 0 0 6px;
    }}
    h1 {{ margin: 0 0 8px; font-size: 24px; line-height: 1.25; }}
    .meta {{ margin: 0; font-size: 13px; color: var(--dim); }}
    .meta strong {{ color: var(--text); }}
    .nav {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 14px;
    }}
    .pill {{
      display: inline-block;
      padding: 6px 12px;
      border-radius: 999px;
      background: #17233a;
      border: 1px solid #2b3f63;
      color: var(--text);
      text-decoration: none;
      font-size: 13px;
    }}
    .pill:hover {{ border-color: var(--gold); color: var(--gold); }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 16px;
    }}
    .card {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 14px;
    }}
    .card-head {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 10px;
      margin-bottom: 10px;
    }}
    .card h2 {{ margin: 0 0 3px; font-size: 16px; color: var(--gold); }}
    .sub {{ margin: 0; font-size: 12px; color: var(--dim); }}
    .stat {{
      text-align: right;
      font-size: 12px;
      white-space: nowrap;
      color: var(--dim);
    }}
    .stat strong {{ display: block; font-size: 15px; color: var(--text); }}
    .stat strong.gold {{ color: var(--gold); }}
    .card img {{
      width: 100%;
      height: auto;
      display: block;
      border-radius: 8px;
    }}
    footer {{
      margin-top: 24px;
      text-align: center;
      font-size: 12px;
      color: var(--dim);
    }}
    footer a {{ color: var(--accent); text-decoration: none; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <p class="eyebrow">GEMINIDS 2026 // AUTO-UPDATED CLOUD TRACKER · {t_badge}</p>
      <h1>2026 双子座流星雨 · 观测夜多模式云量追踪</h1>
      <p class="meta">最近自动刷新：<strong>{t_str}</strong>（GitHub Actions 每 3 小时抓取 8 确定性模式 + 4 集合预报自动重绘）</p>
      <div class="nav">
        {"".join(nav_html)}
        <a class="pill" href="cloud_all.png?v={bust}" target="_blank" rel="noopener">5地全景大图 ↗</a>
        <a class="pill" href="meta.json?v={bust}" target="_blank" rel="noopener">meta.json</a>
      </div>
    </header>
    <main class="grid">
      {"".join(cards_html)}
    </main>
    <footer>
      数据源：ECMWF · NOAA/NCEP · DWD · UKMO · Météo-France · JMA · CMA · ECCC（经 Open-Meteo）<br>
      模式预报非实况，出发前请结合 METAR 与风云四号 / 葵花九号卫星云图复核。
    </footer>
  </div>
</body>
</html>
"""
    (out_dir / "index.html").write_text(html, encoding="utf-8")


def build(out_dir: Path):
    t_now = dt.datetime.now(TZ_BJT)
    primary_date = "2026-12-12"
    T_days = (dt.date.fromisoformat(primary_date) - t_now.date()).days
    base = {k: w for k, _, _, w in DET_MODELS}

    results = []
    meta_all = {
        "primary_date": primary_date,
        "fetched_at": t_now.isoformat(timespec="seconds"),
        "t_days": T_days,
        "sites": {},
    }

    for site in SITES:
        slots = night_slots(site["night"])
        sources, meta = pull(site, slots)
        det = [s for s in sources if s.kind == "det"]
        ens = [s for s in sources if s.kind == "ens"]

        site_T = (dt.date.fromisoformat(site["night"]) - t_now.date()).days
        lead = 24.0 * max(0, site_T)
        scored = [
            (s, base[s.key] * math.exp(-max(0.0, lead - 24) / (24 * DECAY_DAYS)))
            for s in det
            if s.total
        ]

        cons = {
            sl: (
                weighted_median([(x.total[sl], w) for x, w in scored if sl in x.total])
                if any(sl in x.total for x, _ in scored)
                else None
            )
            for sl in slots
        }

        scores = {}
        for sl in slots:
            if cons[sl] is None:
                continue
            lows = [x.low[sl] for x, _ in scored if sl in x.low]
            highs = [x.high[sl] for x, _ in scored if sl in x.high]
            scores[sl] = star_score(
                cons[sl],
                sum(lows) / len(lows) if lows else None,
                sum(highs) / len(highs) if highs else None,
            )

        rows = [
            dict(kind="det", label=s.label, active=s.active, values=s.total, reason=s.reason)
            for s in det
        ]
        rows += [
            dict(kind="ens", label=s.label, n=s.n, active=bool(s.members), values=s.total, reason=s.reason)
            for s in ens
        ]
        rows.append(dict(kind="cons", label="共识", active=bool(scores), values=cons, reason="无有效共识"))

        win, wval = best_window(slots, scores)
        vals = sorted(x for x in cons.values() if x is not None)
        median = vals[len(vals) // 2] if vals else None
        ens_ok = [s for s in ens if s.members]
        per = [p_below(s, sl, 30) for s in ens_ok for sl in slots if sl in s.members]
        pb = sum(per) / len(per) if per else None

        n_det, n_ens = len(scored), len(ens_ok)
        cov_hours = sum(1 for x in cons.values() if x is not None)

        if win:
            headline = f"最佳窗口 {hhmm(win[0])} – {hhmm(win[1])}　适宜度 {wval:.0f}"
        elif not n_det and not n_ens:
            headline = "时效未到，这一夜还没有任何模式"
        elif not n_det:
            headline = "仅有集合覆盖，暂不给共识"
        else:
            headline = "覆盖不完整，暂不给窗口"

        detail = (
            f"{n_det}/8 确定性模式 + {n_ens}/4 集合参与，共识覆盖 {cov_hours}/{len(slots)} 小时；"
            f"{'样本充足' if n_det >= 5 else '样本偏少'}，"
            f"{'结论可作行程依据' if n_det >= 5 and site_T <= 5 else '仅作趋势参考'}。"
        )
        note = None
        if n_det == 0:
            note = "→ T-10 后再跑，届时 ECMWF / ICON / JMA 才覆盖到这一夜。"

        v = dict(
            rows=rows,
            scores=scores,
            median_cloud=median,
            p_clear=pb,
            headline=headline,
            detail=detail,
            note=note,
            cov=(n_det, n_ens),
        )
        results.append((site, v, slots))

        render_single(site, v, slots, out_dir / "sites" / f'cloud_{site["key"]}.png', t_now)
        meta_all["sites"][site["key"]] = dict(
            night=site["night"],
            name=site["name"],
            title=site["title"],
            median_cloud=round(median, 1) if median is not None else None,
            p_clear=round(pb, 1) if pb is not None else None,
            headline=headline,
            meta=meta,
            sources=[
                dict(
                    key=s.key,
                    label=s.label,
                    kind=s.kind,
                    last_valid=s.last_valid,
                    error=s.error,
                    hours=len(s.total),
                )
                for s in sources
            ],
        )

    render_overview(results, out_dir / "cloud_all.png", t_now, T_days)
    write_dashboard(results, out_dir, t_now, T_days)
    (out_dir / "meta.json").write_text(json.dumps(meta_all, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs")
    args = ap.parse_args()
    out_dir = Path(args.out)
    results = build(out_dir)
    print(f"Generated weather charts & dashboard in {out_dir}/")
    for site, v, _ in results:
        med = "—" if v["median_cloud"] is None else f'{v["median_cloud"]:.0f}%'
        pc = "—" if v["p_clear"] is None else f'{v["p_clear"]:.0f}%'
        print(f'  {site["name"]:5s} ({site["night"]})  中位云量 {med:>4s}  P(<30%) {pc:>4s}  {v["headline"]}')


if __name__ == "__main__":
    main()
