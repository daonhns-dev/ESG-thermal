"""PoC 실험 A 보완: 제품 기본 `roi` 모드(노면 영역 세로 3·4분할, 칸마다 배경·MAD 재계산) vs `road` 모드(노면 전체 한 번).

re_testbed 기본 설정(configs/default.yaml: roi.analysis_mode=roi, top_frac 0.55, 3 또는 4 등분)은 칸마다
robust_zscore를 따로 계산한다. 실험 A·top-k 재평가는 노면 전체(`road`)로만 계산했다. 같은 주입 표본으로 비교한다.
- 입력: results/poc_A_synthetic_20261222/ 저장 프레임(새 주입 없음), 노면 판정표 v2
- 모드: road(노면 ROI 전체), grid3, grid4(re_testbed.roi.grid_roi로 칸을 나눠 칸마다 score_map 후 이어 붙임)
- 지표:
  1) 이어 붙인 맵 전체 기준: top-1/3/5 적중, FROC(비주입 프레임 오탐 예산 0.5/1/2/3개, 낮·밤 따로) — poc_a_topk와 같은 정의
  2) 칸 기준(제품 검토 화면처럼 주입 중심 xc가 든 칸 하나만 봄): top-1 적중과 같은 칸의 우연 적중.
     공정 비교를 위해 모든 모드에서 3칸(cell3_top1)·4칸(cell4_top1) 기준을 함께 계산(road는 전체 맵의 봉우리를 칸으로 제한)
  3) 진단: 비주입 프레임 봉우리 x 위치 → 칸 경계(±8 px) 봉우리 비율
출력: results/poc_A_roimode_20261224_v2/ (첫 실행 _20261224/은 칸 기준을 자기 모드 칸으로만 계산)
      (per_injection.csv, clean_peaks.csv, summary_topk.csv, summary_froc.csv, roimode_config.json)

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_roimode.py \
      --run results/poc_A_synthetic_20261222 --out results/poc_A_roimode_20261224_v2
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
from re_testbed.roi import default_analysis_roi, grid_roi  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import DELTAS, H, TOP_FRAC, W, WIDTHS_M, gaussian_field  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_topk import FP_BUDGETS, KS, LABELS, PEAK_MIN, peaks  # noqa: E402

SEED = 20261224
SIGMAS = (45, 90)
MODES = {"road": 1, "grid3": 3, "grid4": 4}
_G: dict = {}


def cells(n: int):
    if n == 1:
        return [default_analysis_roi((H, W), TOP_FRAC)]
    return [grid_roi((H, W), TOP_FRAC, n, i) for i in range(n)]


def mode_map(img: np.ndarray, n: int, sig: int) -> np.ndarray:
    """노면 ROI 행만 담은 점수맵(행 y0~H). 칸마다 따로 robust_zscore 후 이어 붙임."""
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    out = np.full((y1 - y0, W), np.nan, np.float32)
    for x0, cy0, x1, cy1 in cells(n):
        out[:, x0:x1] = score_map(img[cy0:cy1, x0:x1], algorithm="robust_zscore", bg_method="gaussian", bg_param=sig)
    return out


def _init(run: str):
    r = Path(run)
    _G["clean"] = np.load(r / "frames_clean_raw.npy", mmap_mode="r")
    _G["inj"] = {w: np.load(r / f"frames_injected_raw_w{w:g}m.npy", mmap_mode="r") for w in WIDTHS_M}
    _G["df"] = pd.read_csv(r / "injections.csv")


def _cell_rank(ys, xs, inside, x0, x1):
    sel = (xs >= x0) & (xs < x1)
    ins = inside[sel]
    return int(np.argmax(ins)) + 1 if ins.any() else 0


def _work(frame_id: int):
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    clean = _G["clean"][frame_id].astype(np.float32) / 100.0
    sub = _G["df"][_G["df"].frame_id == frame_id]
    rows, clean_rows, cpk = [], [], {}
    for mode, n in MODES.items():
        for sig in SIGMAS:
            pk = peaks(mode_map(clean, n, sig))
            cpk[(mode, sig)] = pk
            clean_rows.append(dict(frame_id=frame_id, mode=mode, sigma=sig, scores=json.dumps(np.round(pk[2], 3).tolist()),
                                   peak_x=json.dumps(pk[1].tolist())))
    for r in sub.itertuples():
        mask = (gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) >= 0.5)[y0:y1]
        stack = _G["inj"][r.width_m]
        cell_of = {n: next(c for c in cells(n) if c[0] <= r.xc < c[2]) for n in (3, 4)}
        for mode, n in MODES.items():
            for sig in SIGMAS:
                for d in [0.0] + DELTAS:
                    if d == 0.0:
                        ys, xs, v = cpk[(mode, sig)]
                    else:
                        img = stack[DELTAS.index(d), r.inj_id].astype(np.float32) / 100.0
                        ys, xs, v = peaks(mode_map(img, n, sig))
                    inside = mask[ys, xs] if len(ys) else np.zeros(0, bool)
                    rows.append(dict(inj_id=r.inj_id, width_m=r.width_m, mode=mode, sigma=sig, delta=d,
                                     first_in_rank=int(np.argmax(inside)) + 1 if inside.any() else 0,
                                     cell3_rank=_cell_rank(ys, xs, inside, cell_of[3][0], cell_of[3][2]) if len(ys) else 0,
                                     cell4_rank=_cell_rank(ys, xs, inside, cell_of[4][0], cell_of[4][2]) if len(ys) else 0,
                                     best_in=float(v[inside].max()) if inside.any() else -np.inf))
    return rows, clean_rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--summary-only", action="store_true", help="저장된 per_injection.csv·clean_peaks.csv로 요약만 다시 계산")
    args = ap.parse_args()
    t0 = time.time()
    np.random.seed(SEED)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=args.summary_only)
    inj = pd.read_csv(Path(args.run) / "injections.csv")
    if args.summary_only:
        P = pd.read_csv(out / "per_injection.csv")
        C = pd.read_csv(out / "clean_peaks.csv").rename(columns={"xs": "peak_x"})
    else:
        with Pool(args.workers, initializer=_init, initargs=(args.run,)) as pool:
            res = pool.map(_work, sorted(inj.frame_id.unique()), chunksize=2)
        P = pd.DataFrame([r for a, _ in res for r in a])
        C = pd.DataFrame([r for _, b in res for r in b])
        P.to_csv(out / "per_injection.csv", index=False)
        C.to_csv(out / "clean_peaks.csv", index=False)
        print(f"scored ({time.time() - t0:.0f}s)", flush=True)

    lab = pd.read_csv(LABELS)[["inj_id", "surface"]]
    meta = inj[["inj_id", "group"]].drop_duplicates("inj_id").merge(lab, on="inj_id")
    meta["tod"] = np.where(meta.group == "random_night", "night", "day")
    P = P.merge(meta[["inj_id", "tod", "surface"]], on="inj_id")
    P = P[P.surface == "road"]

    tk = []
    for (tod, mode, sig, w, d), g in P.groupby(["tod", "mode", "sigma", "width_m", "delta"]):
        row = dict(tod=tod, mode=mode, sigma=sig, width_m=w, delta=d, n=len(g))
        for k in KS:
            row[f"top{k}"] = round(float(((g.first_in_rank >= 1) & (g.first_in_rank <= k)).mean()), 4)
        row["cell3_top1"] = round(float((g.cell3_rank == 1).mean()), 4)
        row["cell4_top1"] = round(float((g.cell4_rank == 1).mean()), 4)
        tk.append(row)
    TK = pd.DataFrame(tk)
    keys = ["tod", "mode", "sigma", "width_m"]
    mc = ["top1", "top3", "top5", "cell3_top1", "cell4_top1"]
    cl = TK[TK.delta == 0][keys + mc].rename(columns={c: c + "_clean" for c in mc})
    TK = TK[TK.delta > 0].merge(cl, on=keys)
    TK.to_csv(out / "summary_topk.csv", index=False)

    fr_tod = inj.drop_duplicates("frame_id").set_index("frame_id").group.map(
        lambda g: "night" if g == "random_night" else "day")
    fr = []
    for (mode, sig), cm in C.groupby(["mode", "sigma"]):
        for tod in ["day", "night"]:
            sc = [np.array(json.loads(s)) for f, s in zip(cm.frame_id, cm.scores) if fr_tod[f] == tod]
            allv = np.sort(np.concatenate(sc))[::-1]
            for budget in FP_BUDGETS:
                k = int(budget * len(sc))
                t = float(allv[k]) if k < len(allv) else PEAK_MIN
                g = P[(P["mode"] == mode) & (P.sigma == sig) & (P.tod == tod) & (P.delta > 0)]
                for (w, d), gg in g.groupby(["width_m", "delta"]):
                    fr.append(dict(tod=tod, mode=mode, sigma=sig, fp_per_frame=budget, thr=round(t, 3), width_m=w,
                                   delta=d, n=len(gg), detect=round(float((gg.best_in >= t).mean()), 4)))
    FR = pd.DataFrame(fr)
    FR.to_csv(out / "summary_froc.csv", index=False)

    # 진단: 비주입 프레임 상위 3개 봉우리 중 칸 경계(±8 px) 비율
    bd = []
    for (mode, sig), cm in C.groupby(["mode", "sigma"]):
        edges = sorted({c[0] for n in (3, 4) for c in cells(n)} - {0})
        for tod in ["day", "night"]:
            xs = np.concatenate([np.array(json.loads(x))[:3] for f, x in zip(cm.frame_id, cm["peak_x"]) if fr_tod[f] == tod])
            own = [c[0] for c in cells(MODES[mode])][1:] or edges
            bd.append(dict(mode=mode, sigma=sig, tod=tod, n_peaks=len(xs),
                           near_own_edge=round(float(np.mean([min(abs(x - e) for e in own) <= 8 for x in xs])), 4)))
    BD = pd.DataFrame(bd)
    BD.to_csv(out / "clean_peak_edges.csv", index=False)
    cfg = dict(created="2026-12-24", seed=SEED, run=args.run, modes=MODES, sigmas=SIGMAS, top_frac=TOP_FRAC,
               cells={m: cells(n) for m, n in MODES.items()}, labels=str(LABELS), peak_min=PEAK_MIN,
               fp_budgets=FP_BUDGETS, runtime_s=round(time.time() - t0))
    (out / "roimode_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")

    v = TK[TK.delta.isin([1, 2, 5, 10]) & (TK.width_m == 1.0)]
    with pd.option_context("display.width", 220, "display.max_rows", 300):
        print(v.pivot_table(index=["tod", "sigma", "delta"], columns="mode", values=["top1", "cell3_top1", "cell4_top1"]).to_string())
        print(v.groupby(["tod", "sigma", "mode"])[["top1_clean", "cell3_top1_clean", "cell4_top1_clean"]].first().to_string())
        print(BD.to_string(index=False))
        f = FR[FR.delta.isin([1, 2, 5, 10]) & (FR.width_m == 1.0) & FR.fp_per_frame.isin([0.5, 1.0, 3.0])]
        print(f.pivot_table(index=["tod", "sigma", "delta", "fp_per_frame"], columns="mode", values="detect").to_string())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
