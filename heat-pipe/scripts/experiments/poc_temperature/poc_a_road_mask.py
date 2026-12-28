"""PoC 실험 A 재집계: 주입 위치의 노면 여부별 지표 (2026-12-23).

배경: 실험 A의 주입 중심은 "프레임 하단 ROI" 안 무작위라, 낮 프레임에서는 차량·보도 위에도 떨어졌다.
열화상 특징(IQR·기울기)으로 노면을 거르려 했으나 도색·그림자 노면이 같이 빠져서(낙관 편향) 폐기하고,
382곳을 사람이 직접 판정했다(판정자: Claude Code 육안, 1 m FWHM 타원 중심 기준).
  road            : 아스팔트 노면 (도색·그림자·맨홀·차선 포함 — 실제 운영 잡음이므로 유지)
  vehicle_person  : 타원 중심 또는 대부분이 차량·사람 위
  other_offroad   : 보도·연석·펜스·화단·콘·볼라드
판정표: site_surface_labels_20261223.csv (주입 위치 inj_id 단위, 폭·ΔT 공통)

새 주입 없이 기존 per_injection_metrics.csv를 노면 여부로 나눠 다시 집계한다.

실행 (heat-pipe/ 에서):
    python scripts/experiments/poc_temperature/poc_a_road_mask.py --run results/poc_A_synthetic_20261222
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.experiments.poc_temperature.poc_a_synthetic import SEED, summarize  # noqa: E402

LABELS = Path(__file__).with_name("site_surface_labels_20261223.csv")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, help="실험 A 결과 폴더")
    ap.add_argument("--out-name", default="road_mask_20261223")
    ap.add_argument("--labels", default=str(LABELS), help="노면 판정표 (v2: site_surface_labels_20261224.csv, Codex 검수 4곳 수정)")
    args = ap.parse_args()

    run = Path(args.run)
    out = run / args.out_name
    out.mkdir(exist_ok=False)
    res = pd.read_csv(run / "per_injection_metrics.csv")
    inj = pd.read_csv(run / "injections.csv")
    lab = pd.read_csv(args.labels)[["inj_id", "surface"]]
    inj = inj.merge(lab, on="inj_id")
    inj["tod"] = np.where(inj.group == "random_night", "night", "day")  # 라벨 프레임은 전부 낮 세션
    inj["subset"] = inj.tod + "_" + inj.surface

    parts = []
    for subset, g_inj in inj.groupby("subset"):
        ids = set(g_inj.inj_id)
        if len(ids) < 20:  # 표본 너무 작은 칸은 생략 (night_vehicle 1, night_other 2)
            continue
        s = summarize(res[res.inj_id.isin(ids)], g_inj, np.random.default_rng(SEED + 3), n_boot=200)
        s.insert(0, "subset", subset)
        s.insert(1, "n_sites", len(ids))
        parts.append(s)
    summ = pd.concat(parts, ignore_index=True)
    summ.to_csv(out / "summary_by_surface.csv", index=False)

    counts = pd.crosstab(inj.drop_duplicates("inj_id").group, inj.drop_duplicates("inj_id").surface, margins=True)
    counts.to_csv(out / "surface_counts.csv")
    print(counts)
    cols = ["subset", "n_sites", "width_m", "delta", "auc", "auc_lo", "auc_hi", "loc_hit", "loc_hit_clean",
            "detect_z3", "detect_z3_clean", "fp_clean"]
    view = summ[summ.method.isin(["robust_zscore", "robust_zscore_g90"]) & summ.delta.isin([1, 2, 3, 5, 10])]
    with pd.option_context("display.width", 250, "display.max_rows", 500):
        for m, g in view.groupby("method"):
            print(f"\n== {m}")
            print(g[cols].to_string(index=False))
    print("->", out)


if __name__ == "__main__":
    main()
