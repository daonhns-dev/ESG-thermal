"""가는 구조 감점(poc_a_thin_penalty.py)을 실험 A 원래 표본(낮·밤, 노면 판정 v2)에 적용한다. 낮 장면 확인용.

- 입력: results/poc_A_synthetic_20261222/ 저장 프레임(uint16 memmap, 8월이라 부호 문제 없음), injections.csv, 판정표 v2
- 점수: robust_zscore σ45, 봉우리·모양·감점 변형은 poc_a_thin_penalty와 같다(E·λ는 8월 밤 독립 세트에서 이미 고른 값 포함)
- 임계값: 낮·밤 따로, 비주입 프레임 후보 수 = 프레임당 1·3개가 되는 점수(poc_a_topk와 같은 방식)
출력: results/poc_A_thin_penalty_A_<날짜>/ (peaks_raw.csv.gz, summary.csv)

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_thin_penalty_a.py \
      --run results/poc_A_synthetic_20261222 --out results/poc_A_thin_penalty_A_20261224
"""
import argparse
import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from re_testbed.algorithms import score_map  # noqa: E402
from re_testbed.roi import default_analysis_roi  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import DELTAS as A_DELTAS, H, TOP_FRAC, W, gaussian_field  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_thin_penalty import (  # noqa: E402
    BUDGETS, DELTAS, SIGMA, VARIANTS, WIDTHS, _peaks_rows, apply_variant,
)
from scripts.experiments.poc_temperature.poc_a_topk import LABELS  # noqa: E402

SEED = 20261224
_G: dict = {}


def _init(run: str):
    r = Path(run)
    _G["clean"] = np.load(r / "frames_clean_raw.npy", mmap_mode="r")
    _G["inj"] = {w: np.load(r / f"frames_injected_raw_w{w:g}m.npy", mmap_mode="r") for w in WIDTHS}
    _G["df"] = pd.read_csv(r / "injections.csv")


def _work(frame_id: int):
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    kw = dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=SIGMA)
    clean = _G["clean"][frame_id].astype(np.float32)[y0:y1] / 100.0
    rows = _peaks_rows(score_map(clean, **kw), None, dict(frame_id=frame_id, inj_id=-1, width_m=0.0, delta=0.0))
    sub = _G["df"][(_G["df"].frame_id == frame_id) & _G["df"].width_m.isin(WIDTHS)]
    for r in sub.itertuples():
        mask = (gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) >= 0.5)[y0:y1]
        for d in DELTAS:
            img = _G["inj"][r.width_m][A_DELTAS.index(d), r.inj_id].astype(np.float32)[y0:y1] / 100.0
            rows += _peaks_rows(score_map(img, **kw), mask,
                                dict(frame_id=frame_id, inj_id=r.inj_id, width_m=r.width_m, delta=d))
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    inj = pd.read_csv(Path(args.run) / "injections.csv")
    with Pool(args.workers, initializer=_init, initargs=(args.run,)) as pool:
        res = pool.map(_work, sorted(inj.frame_id.unique()), chunksize=2)
    R = pd.DataFrame([r for a in res for r in a])
    R.to_csv(out / "peaks_raw.csv.gz", index=False)
    print(f"scored ({time.time() - t0:.0f}s)", flush=True)

    ftod = inj.drop_duplicates("frame_id").set_index("frame_id").group.map(lambda g: "night" if g == "random_night" else "day")
    R["tod"] = R.frame_id.map(ftod)
    lab = pd.read_csv(LABELS)[["inj_id", "surface"]]
    key = ["inj_id", "width_m", "delta"]
    rows = []
    for vname, spec in VARIANTS.items():
        R["s"] = apply_variant(R, spec)
        Rk = R[R.s >= 1.0]
        cl = Rk[Rk.inj_id < 0]
        thr = {}
        for tod in ["day", "night"]:
            nfr = int((ftod == tod).sum())
            allv = np.sort(cl[cl.tod == tod].s.to_numpy())[::-1]
            for b in BUDGETS:
                k = int(b * nfr)
                thr[(tod, b)] = allv[k] if k < len(allv) else 1.0
        ii = Rk[Rk.inj_id >= 0].sort_values(key + ["s"], ascending=[True, True, True, False])
        ii["rank"] = ii.groupby(key).cumcount() + 1
        first = ii[ii.inside].groupby(key).agg(first_rank=("rank", "min"), best=("s", "max"))
        M = R[R.inj_id >= 0][key + ["tod"]].drop_duplicates(key).join(first, on=key).merge(lab, on="inj_id")
        M = M[M.surface == "road"]
        M["first_rank"] = M.first_rank.fillna(0)
        M["best"] = M.best.fillna(-np.inf)
        for b in BUDGETS:
            M[f"det{b:g}"] = [bb >= thr[(t, b)] for bb, t in zip(M.best, M.tod)]
        for (tod, w, d), g in M.groupby(["tod", "width_m", "delta"]):
            rows.append(dict(variant=vname, tod=tod, width_m=w, delta=d, n=len(g),
                             top1=round(float((g.first_rank == 1).mean()), 4),
                             top3=round(float(((g.first_rank >= 1) & (g.first_rank <= 3)).mean()), 4),
                             det1=round(float(g.det1.mean()), 4), det3=round(float(g.det3.mean()), 4),
                             thr1=round(float(thr[(tod, 1.0)]), 3)))
    S = pd.DataFrame(rows)
    S.to_csv(out / "summary.csv", index=False)
    cfg = dict(created="2026-12-24", seed=SEED, run=args.run, variants=VARIANTS, sigma=SIGMA, deltas=DELTAS,
               widths_m=WIDTHS, budgets=BUDGETS, labels=str(LABELS), runtime_s=round(time.time() - t0))
    (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    with pd.option_context("display.width", 250):
        print(S.pivot_table(index=["tod", "variant"], columns=["width_m", "delta"], values=["top1", "det1"])
              .round(2).to_string())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
