"""PoC 실험 A 재평가: 후보(봉우리) 기준 top-k 적중률과 FROC (Codex 검토 2026-12-24 권고).

실험 A의 국소화는 노면 ROI argmax 한 점(top-1)만 봤다. 실제 운영은 후보 몇 개를 띄우고 사람이 확인하는 방식이라,
같은 점수맵에서 봉우리 후보를 뽑아 다시 본다.
- 입력: results/poc_A_synthetic_20261222/의 clean·주입 프레임(uint16 memmap), injections.csv (새 주입 없음)
- 점수: robust_zscore σ45·σ90 (실험 A와 동일, 노면 ROI 행 158~287)
- 후보: 점수맵 국소 최대(NMS 반경 NMS_R px), 점수 ≥ PEAK_MIN, 상위 MAX_PEAKS개
- 지표:
  - top-k 적중: 상위 k개(1/3/5) 후보 중 하나가 FWHM 타원 안. 같은 위치의 비주입 프레임 값 = 우연 적중
  - FROC: 임계값 t에서 탐지 = 타원 안 후보 최고 점수 ≥ t, 오탐 = 비주입 프레임에서 점수 ≥ t인 후보 수/프레임.
    운영 오탐 예산(프레임당 0.5/1/2/3개)에 맞는 t를 비주입 프레임에서 정하고 그 t의 탐지율을 보고
- 집계: 노면 판정표 v2(site_surface_labels_20261224.csv)로 낮/밤 노면 위치만
출력: results/poc_A_topk_20261224_v2/ (per_injection_peaks.csv, clean_peaks.csv, summary_topk.csv, summary_froc.csv)

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_topk.py --run results/poc_A_synthetic_20261222 \
      --out results/poc_A_topk_20261224
"""
import argparse
import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.ndimage import maximum_filter

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from re_testbed.algorithms import score_map  # noqa: E402
from re_testbed.roi import default_analysis_roi  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import (  # noqa: E402
    DELTAS, H, TOP_FRAC, W, WIDTHS_M, gaussian_field,
)

SEED = 20261224
METHODS = [("robust_zscore", dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=45)),
           ("robust_zscore_g90", dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=90))]
NMS_R = 10
PEAK_MIN = 1.0
MAX_PEAKS = 20
KS = (1, 3, 5)
FP_BUDGETS = (0.5, 1.0, 2.0, 3.0)
LABELS = Path(__file__).with_name("site_surface_labels_20261224.csv")
_G: dict = {}


def peaks(score: np.ndarray):
    s = np.nan_to_num(score, nan=-np.inf)
    mx = maximum_filter(s, size=2 * NMS_R + 1, mode="constant", cval=-np.inf)
    ys, xs = np.where((s == mx) & (s >= PEAK_MIN))
    v = s[ys, xs]
    o = np.argsort(-v)[:MAX_PEAKS]
    return ys[o], xs[o], v[o]


def _init(run: str):
    r = Path(run)
    _G["clean"] = np.load(r / "frames_clean_raw.npy", mmap_mode="r")
    _G["inj"] = {w: np.load(r / f"frames_injected_raw_w{w:g}m.npy", mmap_mode="r") for w in WIDTHS_M}
    _G["df"] = pd.read_csv(r / "injections.csv")


def _work(frame_id: int):
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    clean = _G["clean"][frame_id].astype(np.float32) / 100.0
    sub = _G["df"][_G["df"].frame_id == frame_id]
    clean_rows, rows = [], []
    cpk = {}
    for name, kw in METHODS:
        ys, xs, v = peaks(score_map(clean[y0:y1], **kw))
        cpk[name] = (ys, xs, v)
        clean_rows.append(dict(frame_id=frame_id, method=name, scores=json.dumps(np.round(v, 3).tolist())))
    for r in sub.itertuples():
        mask = (gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) >= 0.5)[y0:y1]
        stack = _G["inj"][r.width_m]
        for name, kw in METHODS:
            for d in [0.0] + DELTAS:
                if d == 0.0:
                    ys, xs, v = cpk[name]
                else:
                    img = stack[DELTAS.index(d), r.inj_id].astype(np.float32) / 100.0
                    ys, xs, v = peaks(score_map(img[y0:y1], **kw))
                inside = mask[ys, xs] if len(ys) else np.zeros(0, bool)
                rank = int(np.argmax(inside)) + 1 if inside.any() else 0
                rows.append(dict(inj_id=r.inj_id, width_m=r.width_m, method=name, delta=d, first_in_rank=rank,
                                 best_in=float(v[inside].max()) if inside.any() else -np.inf,
                                 n_peaks=len(v)))
    return rows, clean_rows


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
    P = pd.DataFrame([r for a, _ in res for r in a])
    C = pd.DataFrame([r for _, b in res for r in b])
    P.to_csv(out / "per_injection_peaks.csv", index=False)
    C.to_csv(out / "clean_peaks.csv", index=False)
    print(f"scored ({time.time() - t0:.0f}s)", flush=True)

    lab = pd.read_csv(LABELS)[["inj_id", "surface"]]
    meta = inj[["inj_id", "group"]].drop_duplicates("inj_id").merge(lab, on="inj_id")
    meta["subset"] = np.where(meta.group == "random_night", "night", "day") + "_" + meta.surface
    P = P.merge(meta[["inj_id", "subset"]], on="inj_id")
    P = P[P.subset.isin(["day_road", "night_road"])]

    # top-k
    tk = []
    for (sub, m, w, d), g in P.groupby(["subset", "method", "width_m", "delta"]):
        row = dict(subset=sub, method=m, width_m=w, delta=d, n=len(g))
        for k in KS:
            row[f"top{k}"] = round(float(((g.first_in_rank >= 1) & (g.first_in_rank <= k)).mean()), 4)
        tk.append(row)
    TK = pd.DataFrame(tk)
    clean_k = TK[TK.delta == 0][["subset", "method", "width_m"] + [f"top{k}" for k in KS]].rename(
        columns={f"top{k}": f"top{k}_clean" for k in KS})
    TK = TK[TK.delta > 0].merge(clean_k, on=["subset", "method", "width_m"])
    TK.to_csv(out / "summary_topk.csv", index=False)

    # FROC: 비주입 프레임 후보 수로 임계값 결정 (낮/밤 따로)
    fr_tod = inj.drop_duplicates("frame_id").set_index("frame_id").group.map(
        lambda g: "night" if g == "random_night" else "day")
    fr = []
    for m in [x for x, _ in METHODS]:
        cm = C[C.method == m]
        for tod in ["day", "night"]:
            sc = [np.array(json.loads(s)) for f, s in zip(cm.frame_id, cm.scores) if fr_tod[f] == tod]
            allv = np.sort(np.concatenate(sc))[::-1]
            nfr = len(sc)
            for budget in FP_BUDGETS:
                k = int(budget * nfr)
                t = float(allv[k]) if k < len(allv) else PEAK_MIN
                g = P[(P.method == m) & (P.subset == f"{tod}_road")]
                for (w, d), gg in g.groupby(["width_m", "delta"]):
                    if d == 0:
                        continue
                    fr.append(dict(tod=tod, method=m, fp_per_frame=budget, thr=round(t, 3), width_m=w, delta=d,
                                   n=len(gg), detect=round(float((gg.best_in >= t).mean()), 4)))
    FR = pd.DataFrame(fr)
    FR.to_csv(out / "summary_froc.csv", index=False)
    cfg = dict(created="2026-12-24", seed=SEED, run=args.run, methods=[m for m, _ in METHODS], nms_r=NMS_R,
               peak_min=PEAK_MIN, max_peaks=MAX_PEAKS, ks=KS, fp_budgets=FP_BUDGETS, labels=str(LABELS),
               runtime_s=round(time.time() - t0))
    (out / "topk_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    v = TK[(TK.method == "robust_zscore") & TK.delta.isin([1, 2, 5, 10]) & TK.width_m.isin([0.5, 1.0])]
    with pd.option_context("display.width", 220, "display.max_rows", 200):
        print(v[["subset", "width_m", "delta", "n", "top1", "top3", "top5", "top1_clean", "top3_clean", "top5_clean"]].to_string(index=False))
        f = FR[(FR.method == "robust_zscore") & FR.delta.isin([1, 2, 5, 10]) & FR.width_m.isin([0.5, 1.0])]
        print(f.pivot_table(index=["tod", "width_m", "delta"], columns="fp_per_frame", values="detect").to_string())
        print(FR.groupby(["tod", "method", "fp_per_frame"]).thr.first())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
