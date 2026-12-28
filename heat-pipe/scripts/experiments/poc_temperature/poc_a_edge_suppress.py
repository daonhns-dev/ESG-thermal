"""PoC 실험 A 보완: 경계(연석·울타리·차선·앞차) 오탐 줄이기. 모양 가정 없는 고전 방식만 비교한다.

독립 검증(poc_a_heldout_night.py)에서 밤 세션 성능 차이는 노면 ROI 안의 강한 경계 구조 때문이었다. 기준선 robust_zscore는
gaussian σ45 배경을 빼서 계단형 경계 주변에 큰 잔차가 생기고, 전역 MAD 하나로 나눠 무늬가 많은 곳의 잡음이 그대로 큰 z가 된다.
비교 변형(모두 노면 ROI 행 158~287, road 모드):
  base      : gaussian σ45 배경, 전역 MAD (= re_testbed robust_zscore)
  med31/61  : 중앙값 배경(창 31·61 px, 1/3 축소 근사). 계단 경계를 보존해 경계 잔차를 줄인다(가는 선은 남음)
  loc       : base 잔차 / max(국소 MAD(창 61), 전역 MAD). 무늬·경계가 많은 곳만 낮춘다. 매끈한 곳은 base와 같다
  med31_loc, med61_loc : 둘의 조합
합성 발열 모양(가우시안·원근 타원)을 쓰는 필터는 순환 평가가 되므로 넣지 않았다.
- 입력: results/poc_A_heldout_night_20261224/의 frames.csv·injections.csv(같은 프레임·위치), 원본 .att(int16) 읽기 전용
- 선택/확인 분리: 변형 선택은 aug_night(8월 39세션)로 하고, tb_night(10~12월 10세션)와 ref_A로 확인한다
- 지표: top-1/top-3, 세션 자체 비주입 프레임으로 정한 오탐 1·3개/프레임 임계값에서의 탐지율(운영 방식)
출력: results/poc_A_edge_suppress_<날짜>/ (per_injection.csv, clean_peaks.csv, summary.csv, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_edge_suppress.py \
      --src results/poc_A_heldout_night_20261224 --out results/poc_A_edge_suppress_20261224
"""
import argparse
import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
from scipy.ndimage import gaussian_filter, median_filter

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from re_testbed.roi import default_analysis_roi  # noqa: E402
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_heldout_night import read_frame  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import H, TOP_FRAC, W, gaussian_field  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_topk import peaks  # noqa: E402

SEED = 20261224
DS = 3  # 중앙값·국소 MAD 계산 축소 배율
DELTAS = [2.0, 5.0]
WIDTHS = [0.5, 1.0]
VARIANTS = ["base", "med31", "med61", "loc", "med31_loc", "med61_loc"]
BUDGETS = (1.0, 3.0)
_G: dict = {}


def _down_median(img: np.ndarray, k: int) -> np.ndarray:
    h, w = img.shape
    small = cv2.resize(img, (w // DS, h // DS), interpolation=cv2.INTER_AREA)
    kk = max(3, (k // DS) | 1)
    return cv2.resize(median_filter(small, size=kk, mode="nearest"), (w, h), interpolation=cv2.INTER_LINEAR)


def score(img: np.ndarray, variant: str) -> np.ndarray:
    if variant.startswith("med"):
        bg = _down_median(img, int(variant[3:5]))
    else:
        bg = gaussian_filter(img, sigma=45.0)
    r = img - bg
    med = np.median(r)
    r = r - med
    gmad = np.median(np.abs(r)) * 1.4826 + 1e-6
    if variant.endswith("loc"):
        lmad = _down_median(np.abs(r), 61) * 1.4826
        return (r / np.maximum(lmad, gmad)).astype(np.float32)
    return (r / gmad).astype(np.float32)


def _init(frames_csv: str, inj_csv: str):
    _G["fr"] = pd.read_csv(frames_csv).set_index("frame_id")
    inj = pd.read_csv(inj_csv)
    _G["inj"] = inj[inj.width_m.isin(WIDTHS)]


def _work(frame_id: int):
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    fr = _G["fr"].loc[frame_id]
    clean = X.to_celsius(read_frame(X.raw_path(fr.session, ".att"), int(fr.frame_idx)).copy())[y0:y1]
    rows, crow, cpk = [], [], {}
    for v in VARIANTS:
        cpk[v] = peaks(score(clean, v))
        crow.append(dict(frame_id=frame_id, variant=v, scores=json.dumps(np.round(cpk[v][2], 3).tolist())))
    for r in _G["inj"][_G["inj"].frame_id == frame_id].itertuples():
        field = gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y)[y0:y1]
        mask = field >= 0.5
        for d in [0.0] + DELTAS:
            img = clean if d == 0 else (clean + np.round(d * field * 100.0) / 100.0).astype(np.float32)
            for v in VARIANTS:
                ys, xs, s = cpk[v] if d == 0 else peaks(score(img, v))
                inside = mask[ys, xs] if len(ys) else np.zeros(0, bool)
                rows.append(dict(inj_id=r.inj_id, frame_id=frame_id, width_m=r.width_m, variant=v, delta=d,
                                 first_in_rank=int(np.argmax(inside)) + 1 if inside.any() else 0,
                                 best_in=float(s[inside].max()) if inside.any() else -np.inf))
    return rows, crow


def summarize(P, C, frames, out):
    key = frames.set_index("frame_id")[["session", "group"]]
    P, C = P.join(key, on="frame_id"), C.join(key, on="frame_id")
    C["s"] = C.scores.map(lambda s: np.array(json.loads(s)))
    thr = {}
    for (sess, v), gc in C.groupby(["session", "variant"]):
        allv = np.sort(np.concatenate(gc.s.to_list()))[::-1]
        for b in BUDGETS:
            k = int(b * len(gc))
            thr[(sess, v, b)] = allv[k] if k < len(allv) else 1.0
    for b in BUDGETS:
        P[f"det{b:g}"] = [bi >= thr[(s, v, b)] for bi, s, v in zip(P.best_in, P.session, P.variant)]
    g = P[P.delta > 0].groupby(["group", "variant", "width_m", "delta"])
    S = pd.DataFrame(dict(n=g.size(), top1=g.first_in_rank.apply(lambda x: (x == 1).mean()),
                          top3=g.first_in_rank.apply(lambda x: ((x >= 1) & (x <= 3)).mean()),
                          det1=g.det1.mean(), det3=g.det3.mean())).round(4).reset_index()
    # 세션 간 편차: 1 m·2℃ 세션별 top-1의 10% 분위
    sp = P[(P.delta == 2.0) & (P.width_m == 1.0)].groupby(["group", "variant", "session"]).first_in_rank.apply(
        lambda x: (x == 1).mean()).groupby(["group", "variant"]).quantile(0.1).round(3).rename("top1_p10_2C_1m")
    S = S.merge(sp.reset_index(), on=["group", "variant"], how="left")
    S.to_csv(out / "summary.csv", index=False)
    return S


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    src, out = Path(args.src), Path(args.out)
    frames = pd.read_csv(src / "frames.csv")
    if args.summary_only:
        P, C = pd.read_csv(out / "per_injection.csv"), pd.read_csv(out / "clean_peaks.csv")
    else:
        out.mkdir(parents=True, exist_ok=False)
        with Pool(args.workers, initializer=_init, initargs=(str(src / "frames.csv"), str(src / "injections.csv"))) as pool:
            res = pool.map(_work, frames.frame_id.tolist(), chunksize=2)
        P = pd.DataFrame([r for a, _ in res for r in a])
        C = pd.DataFrame([r for _, b in res for r in b])
        P.to_csv(out / "per_injection.csv", index=False)
        C.to_csv(out / "clean_peaks.csv", index=False)
        cfg = dict(created="2026-12-24", seed=SEED, src=str(src), variants=VARIANTS, ds=DS, deltas=DELTAS,
                   widths_m=WIDTHS, budgets=BUDGETS, select_on="aug_night", confirm_on=["tb_night", "ref_A"],
                   runtime_s=round(time.time() - t0))
        (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        print(f"scored ({time.time() - t0:.0f}s)", flush=True)
    S = summarize(P, C, frames, out)
    with pd.option_context("display.width", 250, "display.max_rows", 400):
        for grp in ["aug_night", "tb_night", "ref_A"]:
            print(f"== {grp}")
            s = S[(S.group == grp)]
            print(s.pivot_table(index="variant", columns=["width_m", "delta"], values=["top1", "det1"]).round(2)
                  .reindex(VARIANTS).to_string())
            print(s[(s.width_m == 1.0) & (s.delta == 2.0)].set_index("variant")[["top3", "det3", "top1_p10_2C_1m"]]
                  .reindex(VARIANTS).to_string())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
