"""PoC 실험 A-M: 모델 평가 결과를 기준선(robust_zscore σ45)과 노면 여부·낮/밤별로 나란히 집계.

실험 A의 injections.csv·per_injection_metrics.csv와 노면 판정표(site_surface_labels_20261223.csv)를 쓴다.
실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_am_compare.py --mode residual [--eval-dir eval_local_map]
출력: results/poc_A_M_20261223_efficientad_<mode>/<eval-dir>/compare_vs_robust_zscore/summary_by_surface.csv
"""
import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from poc_a_synthetic import SEED, summarize  # noqa: E402

A = Path("results/poc_A_synthetic_20261222")
LABELS = HERE / "site_surface_labels_20261223.csv"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["fixed", "residual", "autoscale"])
    ap.add_argument("--eval-dir", default="eval")
    args = ap.parse_args()

    M = Path(f"results/poc_A_M_20261223_efficientad_{args.mode}") / args.eval_dir
    inj = pd.read_csv(A / "injections.csv").merge(pd.read_csv(LABELS)[["inj_id", "surface"]], on="inj_id")
    inj["tod"] = np.where(inj.group == "random_night", "night", "day")  # 라벨 프레임은 전부 낮 세션
    base = pd.read_csv(A / "per_injection_metrics.csv")
    base = base[base.method == "robust_zscore"]
    res = pd.concat([base, pd.read_csv(M / "per_injection_metrics.csv")])

    subsets = {
        "all": inj,
        "day_road": inj[(inj.tod == "day") & (inj.surface == "road")],
        "night_road": inj[(inj.tod == "night") & (inj.surface == "road")],
        "day_vehicle": inj[(inj.tod == "day") & (inj.surface == "vehicle_person")],
    }
    parts = []
    for name, g in subsets.items():
        ids = set(g.inj_id)
        s = summarize(res[res.inj_id.isin(ids)], g, np.random.default_rng(SEED + 3), n_boot=200)
        s.insert(0, "subset", name)
        s.insert(1, "n_sites", len(ids))
        parts.append(s)
    summ = pd.concat(parts, ignore_index=True)
    out = M / "compare_vs_robust_zscore"
    out.mkdir(exist_ok=True)
    summ.to_csv(out / "summary_by_surface.csv", index=False)

    v = summ[summ.delta.isin([1, 2, 5, 10])]
    piv = v.pivot_table(index=["subset", "width_m", "delta"], columns="method",
                        values=["auc", "loc_hit", "detect_z3"]).round(2)
    with pd.option_context("display.width", 250, "display.max_rows", 500):
        print(piv.to_string())
        print(summ.groupby(["subset", "method"])[["fp_clean", "loc_hit_clean", "detect_z3_clean"]].first().round(3))
    print("->", out)


if __name__ == "__main__":
    main()
