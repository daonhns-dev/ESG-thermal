"""PoC 실험 A 결과 그림: 민감도 곡선 + 대표 패널.

실행 (heat-pipe/ 에서):
    python scripts/experiments/poc_temperature/poc_a_plots.py --out results/poc_A_synthetic_20261222
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from re_testbed.algorithms import score_map  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import (  # noqa: E402
    DELTAS, H, METHODS, TOP_FRAC, W, WIDTHS_M, gaussian_field,
)
from re_testbed.roi import default_analysis_roi  # noqa: E402

SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"]  # dataviz 기본 범주 순서
MARKERS = ["o", "s", "^", "D", "v", "P"]
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"


def style(ax):
    ax.set_facecolor("#fcfcfb")
    ax.grid(True, color=GRID, linewidth=0.8)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(INK2)
    ax.tick_params(colors=INK2, labelsize=8)


def curves(out: Path) -> None:
    s = pd.read_csv(out / "summary_by_condition.csv")
    metrics = [("auc", "paired AUC", (0.4, 1.01)), ("loc_hit", "localization hit rate", (0, 1.01)),
               ("detect_z3", "detected @ z>3 (overlap)", (0, 1.01)), ("fp_per_frame", "false-alarm regions / frame", None)]
    fig, axes = plt.subplots(len(metrics), len(WIDTHS_M), figsize=(13, 12), sharex=True, facecolor="white")
    for j, w in enumerate(WIDTHS_M):
        for i, (col, lab, ylim) in enumerate(metrics):
            ax = axes[i, j]
            style(ax)
            for k, (name, _) in enumerate(METHODS):
                g = s[(s.width_m == w) & (s.method == name)].sort_values("delta")
                ax.plot(g.delta, g[col], color=SERIES[k], marker=MARKERS[k], markersize=5, linewidth=2, label=name)
                if col == "auc":
                    ax.fill_between(g.delta, g.auc_lo, g.auc_hi, color=SERIES[k], alpha=0.12, linewidth=0)
            if col == "auc":
                ax.axhline(0.9, color=INK2, linestyle="--", linewidth=1)
            if col == "loc_hit":
                ax.axhline(0.8, color=INK2, linestyle="--", linewidth=1)
            ax.set_xscale("log")
            ax.set_xticks(DELTAS)
            ax.set_xticklabels([f"{d:g}" for d in DELTAS])
            if ylim:
                ax.set_ylim(*ylim)
            if i == 0:
                ax.set_title(f"width {w:g} m (FWHM)", color=INK, fontsize=11)
            if j == 0:
                ax.set_ylabel(lab, color=INK2, fontsize=9)
            if i == len(metrics) - 1:
                ax.set_xlabel("injected ΔT (°C)", color=INK2, fontsize=9)
    h, l = axes[0, 0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper center", ncol=6, frameon=False, fontsize=9)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(out / "sensitivity_curves.png", dpi=130)
    plt.close(fig)


def panels(out: Path) -> None:
    frames = pd.read_csv(out / "frames.csv")
    inj = pd.read_csv(out / "injections.csv")
    clean = np.load(out / "frames_clean_raw.npy", mmap_mode="r")
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    # 그룹별 첫 프레임 slot0, 폭 1 m, ΔT 2·5 ℃
    picks = []
    for grp in ["labeled_vehicle", "labeled_road_paint", "labeled_road_surface_hotspot", "random_day", "random_night"]:
        fid = frames[frames.group == grp].frame_id.iloc[0]
        picks.append((grp, inj[(inj.frame_id == fid) & (inj.slot == 0) & (inj.width_m == 1.0)].iloc[0]))
    for d in (2.0, 5.0):
        di = DELTAS.index(d)
        ncol = 2 + len(METHODS)
        fig, axes = plt.subplots(len(picks), ncol, figsize=(2.6 * ncol, 2.2 * len(picks)), facecolor="white")
        for i, (grp, r) in enumerate(picks):
            stack = np.load(out / f"frames_injected_raw_w{r.width_m:g}m.npy", mmap_mode="r")
            c = clean[r.frame_id].astype(np.float32) / 100
            x = stack[di, r.inj_id].astype(np.float32) / 100
            mask = gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) >= 0.5
            lo, hi = np.percentile(c, [1, 99])
            imgs = [("clean", c, "inferno", (lo, hi)), (f"+{d:g}°C injected", x, "inferno", (lo, hi))]
            for name, kw in METHODS:
                sm = np.full((H, W), np.nan, np.float32)
                sm[y0:y1] = score_map(x[y0:y1], **kw)
                imgs.append((name, sm, "magma", (0, 6)))
            for j, (t, im, cm, (vmin, vmax)) in enumerate(imgs):
                ax = axes[i, j]
                ax.imshow(im, cmap=cm, vmin=vmin, vmax=vmax)
                ax.contour(mask, levels=[0.5], colors="#1baf7a", linewidths=0.9)
                ax.axhline(y0, color="white", linewidth=0.6, linestyle=":")
                if j >= 2:
                    roi = im[y0:y1]
                    yy, xx = np.unravel_index(np.nanargmax(roi), roi.shape)
                    ax.plot(xx, yy + y0, marker="x", color="#2a78d6", markersize=7, mew=2)
                ax.set_xticks([])
                ax.set_yticks([])
                if i == 0:
                    ax.set_title(t, fontsize=8, color=INK)
                if j == 0:
                    ax.set_ylabel(f"{grp}\n{r.session}#{int(r.frame_idx)}", fontsize=7, color=INK2)
        fig.suptitle(f"Width 1 m, ΔT {d:g}°C — green: injection FWHM, x: score argmax in road ROI, score colour 0–6",
                     fontsize=10, color=INK)
        fig.tight_layout(rect=(0, 0, 1, 0.96))
        fig.savefig(out / f"panel_w1m_d{d:g}.png", dpi=110)
        plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = Path(args.out)
    curves(out)
    panels(out)
    print("plots ->", out)


if __name__ == "__main__":
    main()
